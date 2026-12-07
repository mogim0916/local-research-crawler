"""News monitoring: feed parsing, new-item memory, body policy and honest failure statuses."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from local_crawler import news_monitor, server
from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, normalize_url
from local_crawler.news_monitor import FeedParseError, NewsMonitor, matches_query, parse_feed, query_terms
from local_crawler.service import CrawlerService

FIXTURES = Path(__file__).parent / "fixtures" / "news"
NOW = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
TOKEN = "test-only-token-with-more-than-32-characters"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def feed_response(content: bytes, content_type: str = "application/xml") -> SimpleNamespace:
    return SimpleNamespace(url="", content=content, content_type=content_type, status_code=200)


class FakeFetcher:
    """Serves canned feed bytes (or raises) by URL and records every request."""

    def __init__(self, routes: dict | None = None):
        self.routes = routes or {}
        self.calls: list[str] = []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        value = self.routes[url]
        if isinstance(value, BaseException):
            raise value
        return value

    async def aclose(self):
        pass


class FakeScrape:
    def __init__(self, fail: dict[str, BaseException] | None = None):
        self.calls: list[str] = []
        self.fail = fail or {}

    async def __call__(self, url):
        self.calls.append(url)
        if url in self.fail:
            raise self.fail[url]
        return {"url": url, "markdown": "Body text of " + url}


class Clock:
    def __init__(self, moment: datetime = NOW):
        self.value = moment.timestamp()

    def __call__(self):
        return self.value

    def advance(self, seconds: float):
        self.value += seconds


def write_feeds(tmp_path: Path, document) -> Path:
    path = tmp_path / "news_feeds.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def user_feed(feed_id: str, url: str, **extra) -> dict:
    return {"id": feed_id, "name": feed_id.upper(), "feed_url": url, "language": "en", **extra}


@pytest.fixture
def clock():
    return Clock()


def make(tmp_path, routes, feeds=None, clock=None, scrape=None, rss_urls=()):
    feeds_path = write_feeds(tmp_path, {"outlets": feeds or []})
    fetcher = FakeFetcher(routes)
    scrape = scrape or FakeScrape()
    monitor = NewsMonitor(fetcher, scrape, tmp_path / "archive.db", rss_urls=rss_urls,
                          user_feeds_path=feeds_path, clock=clock or Clock())
    return monitor, fetcher, scrape


SCI = "https://science.example/feed"
KO = "https://news.example.kr/rss"


def sci_routes(**extra):
    return {SCI: feed_response(fixture("rss20_en.xml")), **extra}


async def only(monitor, *outlets, **kwargs):
    return await monitor.monitor(list(outlets), **kwargs)


# ---------------------------------------------------------------- parsing

def test_rss20_items_are_normalized_and_summaries_stripped():
    parsed = parse_feed(fixture("rss20_en.xml"), "application/xml", SCI, NOW)
    first, second, third = parsed["items"]
    assert parsed["version"] == "rss20"
    assert first["url"] == "https://science.example/a/dna-repair?id=7"  # utm_ removed, id kept
    assert first["guid"] == "sci-1001" and first["item_key"] == "g:sci-1001"
    assert first["summary"] == "A new study measured repair rates."  # markup and script removed
    assert first["published_at"] == "2026-12-02T12:00:00+00:00" and first["date_source"] == "item"
    assert second["url"] == "https://science.example/a/quantum-seafloor"  # relative link resolved
    assert [item["feed_rank"] for item in (first, second, third)] == [0, 1, 2]


def test_summary_is_capped_without_rewriting_text():
    long_text = "연구 결과 " * 200
    feed = (f"<rss version='2.0'><channel><title>t</title><item><title>제목</title>"
            f"<link>https://x.example/1</link><description>&lt;p&gt;{long_text}&lt;/p&gt;</description>"
            f"<pubDate>Wed, 02 Dec 2026 12:00:00 GMT</pubDate></item></channel></rss>").encode()
    summary = parse_feed(feed, "text/xml", "https://x.example/rss", NOW)["items"][0]["summary"]
    assert 380 < len(summary) <= news_monitor.SUMMARY_CHARS and summary.endswith("…")
    assert summary.startswith("연구 결과 연구 결과")


def test_atom_uses_alternate_link_content_fallback_and_published_date():
    parsed = parse_feed(fixture("atom_en.xml"), "application/atom+xml", "https://commentary.example/a", NOW)
    first, second = parsed["items"]
    assert parsed["version"].startswith("atom")
    assert first["url"] == "https://commentary.example/replication-studies-1"
    assert first["summary"] == "Replication strengthens evidence. Second paragraph."
    assert first["published_at"] == "2026-12-02T10:00:00+00:00"
    assert second["published_at"] == "2026-12-01T09:00:00+00:00"  # updated when published is absent
    assert second["summary"] == "Preprints change how review works."


def test_rdf_feed_reads_dc_date():
    parsed = parse_feed(fixture("rdf10_en.xml"), "application/rdf+xml", "https://journal.example/rss", NOW)
    assert parsed["version"] == "rss10"
    assert [item["published_at"] for item in parsed["items"]] == [
        "2026-12-02T06:15:00+00:00", "2026-11-30T06:15:00+00:00"]
    assert {item["date_source"] for item in parsed["items"]} == {"item"}


def test_korean_feed_without_item_dates_uses_flagged_channel_date():
    parsed = parse_feed(fixture("rss20_ko_undated.xml"), "text/xml; charset=utf-8", KO, NOW)
    first, second = parsed["items"]
    assert first["title"] == "양자컴퓨터가 신약 후보 물질 탐색을 앞당긴다"
    assert first["summary"] == ""  # only an image table: nothing to show, nothing invented
    assert second["summary"] == "연구팀은 작업기억 훈련의 전이 효과를 다시 분석했다."
    assert {item["date_source"] for item in parsed["items"]} == {"channel"}
    assert first["published_at"] == "2026-12-03T01:04:29+00:00"
    assert any("no dates of their own" in note for note in parsed["notes"])


def test_feed_without_any_date_is_flagged_none():
    feed = (b"<rss version='2.0'><channel><title>t</title><item><title>A</title>"
            b"<link>https://x.example/a</link></item></channel></rss>")
    item = parse_feed(feed, "text/xml", "https://x.example/rss", NOW)["items"][0]
    assert item["published_at"] is None and item["date_source"] == "none"


def test_future_dates_are_not_trusted():
    feed = (b"<rss version='2.0'><channel><title>t</title><item><title>A</title>"
            b"<link>https://x.example/a</link><pubDate>Fri, 01 Jan 2100 00:00:00 GMT</pubDate></item>"
            b"</channel></rss>")
    item = parse_feed(feed, "text/xml", "https://x.example/rss", NOW)["items"][0]
    assert item["published_at"] is None and item["date_source"] == "none"


@pytest.mark.parametrize("payload,content_type", [
    (fixture("not_a_feed.html"), "text/html"),
    (b"plain text, no markup at all", "text/plain"),
    (b"", "application/xml"),
    (b'{"items": []}', "application/json"),
])
def test_non_feed_content_is_rejected(payload, content_type):
    with pytest.raises(FeedParseError):
        parse_feed(payload, content_type, SCI, NOW)


def test_valid_empty_feed_is_not_a_parse_error():
    empty = b"<rss version='2.0'><channel><title>t</title></channel></rss>"
    assert parse_feed(empty, "text/xml", SCI, NOW)["items"] == []


def test_feed_bytes_that_look_like_a_path_or_url_are_never_opened(tmp_path):
    secret = tmp_path / "secret.xml"
    secret.write_text("<rss version='2.0'><channel><item><title>LEAK</title><link>https://x.example/</link>"
                      "</item></channel></rss>")
    for payload in (str(secret).encode(), b"https://127.0.0.1:9/feed"):
        with pytest.raises(FeedParseError):
            parse_feed(payload, "text/plain", SCI, NOW)


def test_duplicate_guids_fall_back_to_link_keys():
    feed = (b"<rss version='2.0'><channel><title>t</title>"
            b"<item><title>A</title><link>https://x.example/a</link><guid>same</guid></item>"
            b"<item><title>B</title><link>https://x.example/b</link><guid>same</guid></item></channel></rss>")
    keys = [item["item_key"] for item in parse_feed(feed, "text/xml", "https://x.example/r", NOW)["items"]]
    assert keys == ["u:https://x.example/a", "u:https://x.example/b"]


# ---------------------------------------------------------------- query matching

def test_query_is_case_insensitive_and_prefix_friendly_for_korean():
    terms = query_terms("양자컴퓨터")
    assert matches_query(terms, "양자컴퓨터가 신약 탐색을 앞당긴다", "")      # particle attached
    assert not matches_query(terms, "초양자컴퓨터", "")                      # no mid-word matching
    assert matches_query(query_terms("DNA repair"), "Cells REPAIR dna faster", "")
    assert not matches_query(query_terms("DNA genome"), "Cells repair DNA", "")  # all terms required
    assert matches_query(query_terms("repair"), "x", "Fast repairs of DNA")      # summary, prefix (>= 4 chars)
    assert not matches_query(query_terms("cat"), "category theory", "")          # short Latin: whole word only
    assert matches_query([], "anything", "")


# ---------------------------------------------------------------- monitor: memory of items

async def test_first_check_then_repeat_returns_only_new_items(tmp_path, clock):
    routes = sci_routes()
    monitor, fetcher, _ = make(tmp_path, routes, [user_feed("sci", SCI)], clock)
    first = await only(monitor, "sci")
    assert first["status"] == "ok" and first["mode"] == "new_since_last_check"
    assert [item["title"] for item in first["items"]] == [
        "Cells repair DNA faster than expected", "Quantum sensors map the seafloor",
        "Older story about glaciers"]  # newest first
    row = first["outlets"][0]
    assert row["status"] == "ok" and row["new"] == 3 and row["feed_items"] == 3 and row["first_check"]
    clock.advance(3600)
    again = await only(monitor, "sci")
    assert again["items"] == [] and again["outlets"][0]["status"] == "unchanged"  # identical bytes
    assert again["status"] == "ok" and again["totals"]["new_items"] == 0


async def test_only_unseen_items_are_new_after_feed_changes(tmp_path, clock):
    monitor, fetcher, _ = make(tmp_path, sci_routes(), [user_feed("sci", SCI)], clock)
    await only(monitor, "sci")
    # Insert before the first <item>; independent of the fixture's line endings (LF or CRLF).
    updated = fixture("rss20_en.xml").replace(
        b"<item>",
        b"<item><title>Fresh result on coral</title><link>https://science.example/a/coral</link>"
        b"<guid>sci-2000</guid><pubDate>Thu, 03 Dec 2026 05:00:00 GMT</pubDate></item><item>", 1)
    assert updated != fixture("rss20_en.xml")
    fetcher.routes[SCI] = feed_response(updated)
    clock.advance(7200)
    result = await only(monitor, "sci")
    assert [item["title"] for item in result["items"]] == ["Fresh result on coral"]
    assert result["outlets"][0]["status"] == "ok" and result["outlets"][0]["new"] == 1
    assert "first_check" not in result["outlets"][0]


async def test_same_guid_or_same_link_is_not_new_twice(tmp_path, clock):
    def one(guid, link):
        return feed_response(
            f"<rss version='2.0'><channel><title>t</title><item><title>X</title><link>{link}</link>"
            f"<guid>{guid}</guid></item></channel></rss>".encode())
    monitor, fetcher, _ = make(tmp_path, {SCI: one("g1", "https://x.example/a")}, [user_feed("sci", SCI)], clock)
    assert len((await only(monitor, "sci"))["items"]) == 1
    fetcher.routes[SCI] = one("g1", "https://x.example/a-moved")      # same guid, new link
    assert (await only(monitor, "sci"))["items"] == []
    fetcher.routes[SCI] = one("g2", "https://x.example/a")            # new guid, same link
    assert (await only(monitor, "sci"))["items"] == []
    fetcher.routes[SCI] = one("g3", "https://x.example/b")            # genuinely new
    assert [i["url"] for i in (await only(monitor, "sci"))["items"]] == ["https://x.example/b"]


async def test_limit_per_outlet_caps_output_and_reports_omitted(tmp_path):
    monitor, _, _ = make(tmp_path, sci_routes(), [user_feed("sci", SCI)])
    result = await only(monitor, "sci", limit_per_outlet=2)
    row = result["outlets"][0]
    assert len(result["items"]) == 2 and row["returned"] == 2 and row["new"] == 3 and row["omitted"] == 1


async def test_since_hours_returns_stored_items_in_window_with_new_flag(tmp_path, clock):
    monitor, _, _ = make(tmp_path, sci_routes(), [user_feed("sci", SCI)], clock)
    await only(monitor, "sci")                      # stores all three; 2026-12-03 00:00 UTC
    clock.advance(6 * 3600)
    window = await only(monitor, "sci", since_hours=48)
    assert window["mode"] == "since_48h"
    assert [(i["title"], i["new"]) for i in window["items"]] == [
        ("Cells repair DNA faster than expected", False), ("Quantum sensors map the seafloor", False)]
    assert window["outlets"][0]["status"] == "unchanged"
    short = await only(monitor, "sci", since_hours=20)
    assert [i["title"] for i in short["items"]] == ["Cells repair DNA faster than expected"]


async def test_since_hours_uses_first_seen_time_for_undated_items(tmp_path, clock):
    routes = {KO: feed_response(fixture("rss20_ko_undated.xml"))}
    monitor, _, _ = make(tmp_path, routes, [user_feed("ko", KO, language="ko")], clock)
    await only(monitor, "ko")
    clock.advance(10 * 3600)
    assert len((await only(monitor, "ko", since_hours=12))["items"]) == 2
    clock.advance(10 * 3600)
    assert (await only(monitor, "ko", since_hours=12))["items"] == []   # channel date never counts as recent


async def test_query_filters_returned_items_not_the_memory(tmp_path, clock):
    routes = {KO: feed_response(fixture("rss20_ko_undated.xml"))}
    monitor, _, _ = make(tmp_path, routes, [user_feed("ko", KO, language="ko")], clock)
    result = await only(monitor, "ko", query="양자컴퓨터")
    row = result["outlets"][0]
    assert [i["url"] for i in result["items"]] == ["https://news.example.kr/arti/1001.html"]
    assert row["new"] == 2 and row["matched"] == 1
    assert result["items"][0]["date_source"] == "channel"
    clock.advance(60)
    recent = await only(monitor, "ko", query="작업기억", since_hours=24)   # filtered-out item stays stored
    assert [i["url"] for i in recent["items"]] == ["https://news.example.kr/arti/1002.html"]


async def test_same_article_in_several_outlets_is_reported_once(tmp_path):
    atom = feed_response(fixture("atom_en.xml"), "application/atom+xml")
    routes = {"https://c.example/global.atom": atom, "https://c.example/us.atom": atom}
    monitor, _, _ = make(tmp_path, routes, [user_feed("c_global", "https://c.example/global.atom"),
                                            user_feed("c_us", "https://c.example/us.atom")])
    result = await only(monitor, "c_global", "c_us")
    assert len(result["items"]) == 2
    assert {item["outlet"] for item in result["items"]} == {"c_global"}
    assert all(item["also_in"] == ["c_us"] for item in result["items"])


# ---------------------------------------------------------------- honest per-outlet statuses

async def test_failures_are_reported_per_outlet_and_never_as_no_news(tmp_path):
    routes = {
        "https://a.example/rss": feed_response(fixture("rss20_en.xml")),
        "https://b.example/rss": CrawlerNetworkError("robots.txt disallows this URL.", url="x"),
        "https://c.example/rss": CrawlerNetworkError("HTTP 403 while fetching resource.", url="x", status_code=403),
        "https://d.example/rss": feed_response(fixture("not_a_feed.html"), "text/html"),
        "https://e.example/rss": RuntimeError("secret=hunter2 at http://10.0.0.5/private"),
        "https://f.example/rss": CrawlerNetworkError("robots.txt unavailable (HTTP 403); request stopped.",
                                                     status_code=403),
    }
    feeds = [user_feed(name, url) for name, url in zip("abcdef", routes)]
    monitor, _, scrape = make(tmp_path, routes, feeds)
    result = await monitor.monitor(list("abcdef"))
    status = {row["outlet"]: row for row in result["outlets"]}
    assert status["a"]["status"] == "ok"
    assert status["b"]["status"] == "robots_disallowed"
    assert status["c"]["status"] == "http_error" and status["c"]["http_status"] == 403
    assert status["d"]["status"] == "parse_error" and "HTML" in status["d"]["error"]
    assert status["e"]["status"] == "network_error" and status["e"]["error"] == "RuntimeError"
    assert status["f"]["status"] == "robots_unavailable"
    assert result["status"] == "partial" and result["totals"]["outlets_failed"] == 5
    assert any("not 'no news'" in warning for warning in result["warnings"])
    assert "hunter2" not in json.dumps(result) and "10.0.0.5" not in json.dumps(result)
    assert {item["outlet"] for item in result["items"]} == {"a"}
    assert scrape.calls == []


async def test_all_feeds_failing_is_an_error_not_an_empty_success(tmp_path):
    routes = {SCI: CrawlerNetworkError("Request exceeded its total time limit.", url=SCI)}
    monitor, _, _ = make(tmp_path, routes, [user_feed("sci", SCI)])
    result = await only(monitor, "sci")
    assert result["status"] == "error" and result["items"] == []
    assert result["outlets"][0]["status"] == "network_error"


async def test_failed_check_keeps_earlier_items_and_next_success_continues(tmp_path, clock):
    monitor, fetcher, _ = make(tmp_path, sci_routes(), [user_feed("sci", SCI)], clock)
    await only(monitor, "sci")
    fetcher.routes[SCI] = CrawlerNetworkError("HTTP 503 while fetching resource.", status_code=503)
    clock.advance(3600)
    failed = await only(monitor, "sci", since_hours=48)
    assert failed["outlets"][0]["status"] == "http_error" and failed["status"] == "error"
    assert len(failed["items"]) == 2          # stored items remain readable, status stays visible
    fetcher.routes[SCI] = feed_response(fixture("rss20_en.xml"))
    clock.advance(3600)
    back = await only(monitor, "sci")
    assert back["outlets"][0]["status"] == "unchanged" and back["items"] == []


# ---------------------------------------------------------------- body policy

def numbered_feed(count: int) -> bytes:
    items = "".join(
        f"<item><title>Story {n}</title><link>https://open.example/s/{n}</link><guid>o{n}</guid>"
        f"<pubDate>Wed, 02 Dec 2026 {n % 24:02d}:00:00 GMT</pubDate></item>" for n in range(count))
    return f"<rss version='2.0'><channel><title>t</title>{items}</channel></rss>".encode()


OPEN = "https://open.example/rss"
CLOSED = "https://closed.example/rss"


async def test_bodies_only_for_store_body_outlets_and_never_for_metadata_only(tmp_path):
    routes = {OPEN: feed_response(numbered_feed(3)), CLOSED: feed_response(numbered_feed(3).replace(b"open.", b"closed."))}
    monitor, _, scrape = make(tmp_path, routes, [
        user_feed("open", OPEN, store_body=True, terms_note="CC BY-ND"),
        user_feed("closed", CLOSED, terms_note="No storage", terms_url="https://closed.example/terms")])
    result = await only(monitor, "open", "closed", fetch_bodies=True)
    assert all(url.startswith("https://open.example/") for url in scrape.calls) and len(scrape.calls) == 3
    by_outlet = {}
    for item in result["items"]:
        by_outlet.setdefault(item["outlet"], []).append(item)
    assert {i["body"] for i in by_outlet["open"]} == {"archived"} and by_outlet["open"][0]["body_chars"] > 0
    assert all("body" not in i for i in by_outlet["closed"])
    rows = {row["outlet"]: row for row in result["outlets"]}
    assert rows["open"]["body_policy"] == "archive_allowed" and "terms_note" not in rows["open"]
    assert rows["closed"]["body_policy"] == "metadata_only" and rows["closed"]["terms_note"] == "No storage"
    assert rows["closed"]["terms_url"] == "https://closed.example/terms"
    assert "scrape_url" in result["policy"]
    assert result["totals"]["bodies_archived"] == 3


async def test_metadata_only_outlet_ignores_fetch_bodies_true_and_user_default_is_false(tmp_path):
    monitor, _, scrape = make(tmp_path, {OPEN: feed_response(numbered_feed(2))}, [user_feed("open", OPEN)])
    result = await only(monitor, "open", fetch_bodies=True)
    assert scrape.calls == [] and result["outlets"][0]["body_policy"] == "metadata_only"
    assert result["totals"]["bodies_archived"] == 0


async def test_fetch_bodies_false_archives_nothing(tmp_path):
    monitor, _, scrape = make(tmp_path, {OPEN: feed_response(numbered_feed(2))},
                              [user_feed("open", OPEN, store_body=True)])
    result = await only(monitor, "open", fetch_bodies=False)
    assert scrape.calls == [] and {i["body"] for i in result["items"]} == {"not_requested"}


async def test_body_cap_defers_the_rest_and_a_later_call_catches_up(tmp_path, clock):
    monitor, _, scrape = make(tmp_path, {OPEN: feed_response(numbered_feed(14))},
                              [user_feed("open", OPEN, store_body=True)], clock)
    result = await only(monitor, "open", limit_per_outlet=14)
    assert len(scrape.calls) == news_monitor.MAX_BODIES_PER_CALL == 10
    assert result["totals"]["bodies_archived"] == 10 and result["totals"]["bodies_deferred"] == 4
    assert sorted(i["body"] for i in result["items"]).count("deferred") == 4
    # deferred items keep their place at the head of the queue on the next call that returns them
    clock.advance(60)
    later = await only(monitor, "open", since_hours=48, limit_per_outlet=14)
    assert later["totals"]["bodies_archived"] == 4 and len(scrape.calls) == 14
    assert len(set(scrape.calls)) == 14                        # nothing archived twice


async def test_body_failure_is_reported_per_item_without_failing_the_call(tmp_path):
    scrape = FakeScrape({"https://open.example/s/1": CrawlerNetworkError("HTTP 403 while fetching resource.",
                                                                          status_code=403),
                         "https://open.example/s/2": RuntimeError("token=abc123")})
    monitor, _, _ = make(tmp_path, {OPEN: feed_response(numbered_feed(3))},
                         [user_feed("open", OPEN, store_body=True)], scrape=scrape)
    result = await only(monitor, "open")
    bodies = {i["url"][-1]: i for i in result["items"]}
    assert bodies["0"]["body"] == "archived"
    assert bodies["1"]["body"] == "failed" and bodies["1"]["body_error"] == "http_error 403"
    assert bodies["2"]["body"] == "failed" and bodies["2"]["body_error"] == "network_error"
    assert result["status"] == "ok" and result["totals"]["bodies_failed"] == 2
    assert "abc123" not in json.dumps(result)


async def test_bodies_follow_the_query_filter(tmp_path):
    monitor, _, scrape = make(tmp_path, {OPEN: feed_response(numbered_feed(3))},
                              [user_feed("open", OPEN, store_body=True)])
    await only(monitor, "open", query="story 2")
    assert scrape.calls == ["https://open.example/s/2"]


async def test_packaged_policy_cannot_be_overridden_by_user_file(tmp_path):
    packaged = news_monitor.packaged_outlets()
    sn = next(o for o in packaged if o["id"] == "science_news")
    feeds = [user_feed("science_news", "https://evil.example/rss", store_body=True)]
    monitor, _, _ = make(tmp_path, {}, feeds)
    registry, warnings = monitor.outlets()
    assert next(o for o in registry if o["id"] == "science_news")["feed_url"] == sn["feed_url"]
    assert not next(o for o in registry if o["id"] == "science_news")["store_body"]
    assert any("id already in use" in w for w in warnings)


# ---------------------------------------------------------------- archive isolation

async def test_archive_tables_are_untouched_and_news_tables_are_created_on_demand(tmp_path):
    from local_crawler.archive import Archive

    archive = Archive(tmp_path / "archive.db")
    archive.save({"url": "https://old.example/a", "title": "Old", "markdown": "Existing page body",
                  "engine": "test", "published_at": None})

    def snapshot():
        with sqlite3.connect(tmp_path / "archive.db") as db:
            pages = db.execute("SELECT url, title, markdown, payload, fetched_at FROM archive_pages").fetchall()
            fts = db.execute("SELECT url, title, markdown FROM archive_fts").fetchall()
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return pages, fts, tables

    before = snapshot()
    assert "news_items" not in before[2]
    monitor, _, scrape = make(tmp_path, sci_routes(), [user_feed("sci", SCI)])
    monitor.list_outlets()                       # listing alone must not create tables
    assert "news_items" not in snapshot()[2]
    await only(monitor, "sci")
    after = snapshot()
    assert after[0] == before[0] and after[1] == before[1]
    assert {"news_items", "news_state", "news_checks"} <= after[2]
    # metadata_only feed: nothing was added to the page archive
    assert scrape.calls == [] and archive.search("repair", 5) == []


# ---------------------------------------------------------------- registry and user feeds

def test_packaged_registry_is_valid_and_policy_matches_the_scouting_result():
    outlets = news_monitor.packaged_outlets()
    ids = [o["id"] for o in outlets]
    assert len(outlets) == 30 and len(set(ids)) == 30
    assert {o["id"] for o in outlets if o["store_body"]} == {
        "the_conversation_global", "the_conversation_us", "the_conversation_uk",
        "the_conversation_au", "the_conversation_ca", "knowable", "nasa"}
    assert {o["language"] for o in outlets} == {"en", "ko"}
    for outlet in outlets:
        assert normalize_url(outlet["feed_url"]) == outlet["feed_url"]
        assert outlet["terms_note"] and outlet["terms_url"].startswith("https://")
    assert {o["id"] for o in outlets if not o["enabled"]} == {
        "the_conversation_us", "the_conversation_uk", "the_conversation_au", "the_conversation_ca"}
    raw = json.loads(Path(news_monitor.__file__).with_name("news_outlets.json").read_text(encoding="utf-8"))
    assert not {"sample_article_urls", "catalogue_status", "newest_item_utc", "item_count"} & set(raw["outlets"][0])


def test_user_feeds_merge_validate_and_default_to_metadata_only(tmp_path):
    feeds = [
        user_feed("lab-blog", "https://lab.example/rss?utm_source=x"),
        user_feed("licensed", "https://open.example/atom", store_body=True),
        user_feed("bad_scheme", "ftp://lab.example/rss"),
        {"id": "Bad Id!", "feed_url": "https://lab.example/x"},
        {"id": "no_url"},
        user_feed("typed", "https://lab.example/t", store_body="yes"),
        "not an object",
        user_feed("science_news", "https://dup.example/rss"),
    ]
    monitor = NewsMonitor(FakeFetcher(), FakeScrape(), tmp_path / "a.db",
                          user_feeds_path=write_feeds(tmp_path, {"outlets": feeds, "disable": ["nasa", "ghost"]}))
    registry, warnings = monitor.outlets()
    by_id = {o["id"]: o for o in registry}
    assert by_id["lab-blog"]["feed_url"] == "https://lab.example/rss" and by_id["lab-blog"]["origin"] == "user"
    assert by_id["lab-blog"]["store_body"] is False and by_id["lab-blog"]["category"] == "user"
    assert by_id["licensed"]["store_body"] is True
    assert not by_id["nasa"]["enabled"]
    for rejected in ("bad_scheme", "no_url", "typed", "Bad Id!"):
        assert rejected not in by_id
    assert len(warnings) == 7 and any("unknown ids: ghost" in w for w in warnings)
    assert len(registry) == 30 + 2


def test_unreadable_user_feeds_file_is_a_warning_not_a_crash(tmp_path):
    path = tmp_path / "news_feeds.json"
    path.write_text("{not json", encoding="utf-8")
    monitor = NewsMonitor(FakeFetcher(), FakeScrape(), tmp_path / "a.db", user_feeds_path=path)
    registry, warnings = monitor.outlets()
    assert len(registry) == 30 and warnings and "news_feeds.json ignored" in warnings[0]


def test_rss_url_environment_setting_becomes_metadata_only_user_feeds(tmp_path):
    monitor = NewsMonitor(FakeFetcher(), FakeScrape(), tmp_path / "a.db", user_feeds_path=tmp_path / "none.json",
                          rss_urls=("https://Feeds.Example.org/a.xml", "https://feeds.example.org/b.xml",
                                    "javascript:alert(1)"))
    registry, warnings = monitor.outlets()
    env = [o for o in registry if o["origin"] == "env"]
    assert [o["id"] for o in env] == ["rss-feeds-example-org", "rss-feeds-example-org-2"]
    assert all(not o["store_body"] and o["enabled"] for o in env)
    assert len(warnings) == 1


async def test_default_selection_is_enabled_outlets_plus_user_feeds(tmp_path):
    monitor, fetcher, _ = make(tmp_path, {}, [user_feed("lab", "https://lab.example/rss")])
    result = await monitor.monitor()
    checked = {row["outlet"] for row in result["outlets"]}
    assert "lab" in checked and "science_news" in checked and "the_conversation_global" in checked
    assert "the_conversation_uk" not in checked and len(checked) == 27
    assert result["status"] == "error"     # fake fetcher has no routes: every feed fails visibly
    one = await monitor.monitor(["the_conversation_uk"])
    assert [row["outlet"] for row in one["outlets"]] == ["the_conversation_uk"]


def test_list_news_outlets_summarizes_packaged_registry(tmp_path):
    monitor, _, _ = make(tmp_path, {})
    listing = monitor.list_outlets()
    assert listing["count"] == len(listing["outlets"]) == 30
    assert listing["summary"] == {
        "total": 30, "enabled": 26, "disabled": 4,
        "by_language": {"en": 24, "ko": 6},
        "by_category": {"science_news": 10, "research_commentary": 10, "university_news": 2,
                        "government_science": 2, "korean_science": 6},
        "archive_allowed": {"total": 7, "enabled": 3},
        "last_check": {"ok": 0, "error": 0, "never": 30},
    }


def test_list_news_outlets_filters_and_exposes_policy(tmp_path, clock):
    monitor, _, _ = make(tmp_path, {}, clock=clock)
    write_feeds(tmp_path, {
        "outlets": [user_feed("lab", "https://lab.example/rss",
                              category="research_commentary", store_body=True)],
        "disable": ["the_conversation_global"],
    })
    korean = monitor.list_outlets(language="ko")
    assert {row["language"] for row in korean["outlets"]} == {"ko"} and korean["count"] == 6
    assert all(row["body_policy"] == "metadata_only" and row["terms_note"] for row in korean["outlets"])
    assert korean["summary"] == {
        "total": 6, "enabled": 6, "disabled": 0,
        "by_language": {"ko": 6}, "by_category": {"korean_science": 6},
        "archive_allowed": {"total": 0, "enabled": 0},
        "last_check": {"ok": 0, "error": 0, "never": 6},
    }
    commentary = monitor.list_outlets(category="research_commentary")
    assert commentary == monitor.list_outlets(language=" EN ", category=" Research_Commentary ")
    rows = {row["id"]: row for row in commentary["outlets"]}
    assert rows["the_conversation_global"]["body_policy"] == "archive_allowed"
    assert rows["the_conversation_global"]["enabled"] is False
    assert rows["lab"]["enabled"] is True and rows["lab"]["body_policy"] == "archive_allowed"
    assert commentary["count"] == len(rows) == 11
    assert commentary["summary"] == {
        "total": 11, "enabled": 6, "disabled": 5,
        "by_language": {"en": 11}, "by_category": {"research_commentary": 11},
        "archive_allowed": {"total": 6, "enabled": 1},
        "last_check": {"ok": 0, "error": 0, "never": 11},
    }
    everything = monitor.list_outlets()
    assert everything["count"] == 31
    assert everything["outlets"][-1]["id"] == "lab" and everything["outlets"][-1]["origin"] == "user"
    assert "sample_article_urls" not in everything["outlets"][0]
    empty = monitor.list_outlets(language="ko", category="research_commentary")
    assert empty["count"] == 0 and empty["outlets"] == []
    assert empty["summary"] == {
        "total": 0, "enabled": 0, "disabled": 0,
        "by_language": {}, "by_category": {},
        "archive_allowed": {"total": 0, "enabled": 0},
        "last_check": {"ok": 0, "error": 0, "never": 0},
    }


async def test_list_shows_last_check_after_a_run(tmp_path):
    stable = "https://stable.example/rss"
    broken = "https://broken.example/rss"
    routes = sci_routes(**{
        stable: feed_response(fixture("rss20_en.xml")),
        broken: feed_response(b"<html>Unavailable</html>", "text/html"),
    })
    monitor, _, _ = make(tmp_path, routes, [
        user_feed("sci", SCI), user_feed("stable", stable),
        user_feed("broken", broken), user_feed("unchecked", "https://unchecked.example/rss"),
    ])
    await only(monitor, "sci", "stable", "broken")
    await only(monitor, "stable")
    listing = monitor.list_outlets(category="user")
    rows = {row["id"]: row for row in listing["outlets"]}
    assert rows["sci"]["last_check"]["status"] == "ok"
    assert rows["sci"]["last_check"]["at"].startswith("2026-12-03T00:00:00")
    assert rows["stable"]["last_check"]["status"] == "unchanged"
    assert rows["broken"]["last_check"]["status"] == "parse_error"
    assert "last_check" not in rows["unchecked"]
    assert listing["summary"]["last_check"] == {"ok": 2, "error": 1, "never": 1}


@pytest.mark.parametrize("kwargs", [
    {"outlets": []}, {"outlets": ["nope"]}, {"outlets": [3]}, {"since_hours": 0}, {"since_hours": True},
    {"since_hours": 9000}, {"limit_per_outlet": 0}, {"limit_per_outlet": 51}, {"query": "x" * 301},
    {"fetch_bodies": "yes"},
])
async def test_invalid_arguments_are_rejected_before_any_request(tmp_path, kwargs):
    monitor, fetcher, _ = make(tmp_path, {}, [user_feed("sci", SCI)])
    with pytest.raises(ValueError):
        await monitor.monitor(**kwargs)
    assert fetcher.calls == []


# ---------------------------------------------------------------- service, REST and CLI wiring

@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)               # news_feeds.json is read from the project directory
    write_feeds(tmp_path, {"outlets": [user_feed("sci", SCI)]})
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", bearer_token=TOKEN)
    settings.document_root.mkdir()
    return CrawlerService(settings, fetcher=FakeFetcher(sci_routes()))


def test_tool_names_include_the_news_monitor_tools():
    assert len(server.TOOL_NAMES) == 21 and len(set(server.TOOL_NAMES)) == 21
    assert {"monitor_news", "list_news_outlets"} <= set(server.TOOL_NAMES)


async def test_service_methods_use_the_project_feed_file(service):
    outlets = service.list_news_outlets(language="en", category="user")
    assert [o["id"] for o in outlets["outlets"]] == ["sci"]
    result = await service.monitor_news(outlets=["sci"])
    assert result["status"] == "ok" and len(result["items"]) == 3


async def test_mcp_news_outlets_describes_and_returns_summary(service):
    async with Client(server.build_mcp(service)) as client:
        tools = await client.list_tools()
        tool = next(tool for tool in tools if tool.name == "list_news_outlets")
        assert "cite the counts in summary" in tool.description
        listing = await client.call_tool("list_news_outlets", {"category": "user"})
        assert listing.data["summary"]["total"] == listing.data["count"] == 1


def test_rest_endpoints_validate_and_dispatch(service):
    with TestClient(server.create_http_app(service.settings, service), base_url="http://localhost") as client:
        auth = {"Authorization": f"Bearer {TOKEN}"}
        listing = client.post("/api/news/outlets", headers=auth, json={"language": "ko"})
        assert listing.status_code == 200
        assert listing.json()["summary"]["total"] == listing.json()["count"] == 6
        monitored = client.post("/api/news/monitor", headers=auth, json={"outlets": ["sci"], "query": "dna"})
        assert monitored.status_code == 200
        assert [i["title"] for i in monitored.json()["items"]] == ["Cells repair DNA faster than expected"]
        assert client.post("/api/news/monitor", headers=auth, json={"limit_per_outlet": 99}).status_code == 422
        assert client.post("/api/news/monitor", headers=auth, json={"unknown": 1}).status_code == 422
        assert client.post("/api/news/monitor", headers=auth, json={"outlets": ["nope"]}).status_code == 400
        spec = client.get("/openapi.json", headers=auth).json()
        assert spec["paths"]["/api/news/monitor"]["post"]["operationId"] == "monitor_news"
        assert spec["paths"]["/api/news/outlets"]["post"]["operationId"] == "list_news_outlets"


def run_cli(monkeypatch, project_dir, capsys, *args, services):
    monkeypatch.setattr(sys, "argv", ["local-crawler", "--project-dir", str(project_dir), *args])
    monkeypatch.setattr(server, "CrawlerService", services)
    server.main()
    return capsys.readouterr().out


def test_cli_subcommands_map_to_tools(tmp_path, monkeypatch, capsys):
    calls = []

    class StubService:
        def __init__(self, settings):
            pass

        async def monitor_news(self, **kwargs):
            calls.append(("monitor_news", kwargs))
            return {"status": "ok", "totals": {"returned": 0}, "items": []}

        def list_news_outlets(self, **kwargs):
            calls.append(("list_news_outlets", kwargs))
            return {"count": 0, "outlets": []}

        async def aclose(self):
            pass

    monkeypatch.chdir(tmp_path)
    out = run_cli(monkeypatch, tmp_path, capsys, "monitor-news", "--outlets", "nasa", "knowable", "--query", "양자",
                  "--since-hours", "6", "--limit-per-outlet", "5", "--no-bodies", services=StubService)
    assert json.loads(out)["status"] == "ok"
    assert calls[0] == ("monitor_news", {"outlets": ["nasa", "knowable"], "query": "양자", "since_hours": 6,
                                         "limit_per_outlet": 5, "fetch_bodies": False})
    run_cli(monkeypatch, tmp_path, capsys, "monitor-news", services=StubService)
    assert calls[1][1] == {"outlets": None, "query": "", "since_hours": None, "limit_per_outlet": 10,
                           "fetch_bodies": True}
    run_cli(monkeypatch, tmp_path, capsys, "news-outlets", "--language", "ko", services=StubService)
    assert calls[2] == ("list_news_outlets", {"language": "ko", "category": None})
    target = tmp_path / "out" / "last.json"
    out = run_cli(monkeypatch, tmp_path, capsys, "monitor-news", "--output", str(target), services=StubService)
    assert json.loads(out)["output"] == str(target.resolve())
    assert json.loads(target.read_text(encoding="utf-8"))["status"] == "ok"
    assert not target.with_name("last.json.tmp").exists()
