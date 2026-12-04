"""search_primary_sources (v0.4 W4-2): Wikisource and Internet Archive, with synthetic payloads
shaped like the live APIs (checked 2026-12-04)."""

import json
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest
from test_network import make_fetcher

from local_crawler.config import Settings
from local_crawler.network import USER_AGENT, CrawlerNetworkError, FetchResult, contact_user_agent, normalize_url
from local_crawler.primary_sources import (PrimarySources, choose_archive_file, guess_language, ia_query,
                                          internet_archive_item)
from local_crawler.service import CrawlerService

WIKISOURCE = {"batchcomplete": True, "query": {"searchinfo": {"totalhits": 2}, "search": [
    {"ns": 0, "title": "狂人日記", "pageid": 101, "wordcount": 4810, "timestamp": "2025-01-02T03:04:05Z",
     "snippet": '<span class="searchmatch">狂人日記</span> 某君昆仲 &amp; 今隱其名'},
    {"ns": 0, "title": "吶喊/狂人日記", "pageid": 102, "wordcount": 4790, "timestamp": "2024-05-06T07:08:09Z",
     "snippet": "吶喊 收錄"},
]}}
ARCHIVE = {"responseHeader": {"status": 0}, "response": {"numFound": 3, "start": 0, "docs": [
    {"identifier": "kuangren-riji-1918", "title": "狂人日記", "creator": ["魯迅"], "date": "1918-05-15T00:00:00Z",
     "language": "chi", "collection": ["americana"], "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/",
     "format": ["DjVuTXT", "Text PDF", "Metadata"]},
    {"identifier": "nahan-lending", "title": "吶喊", "creator": "魯迅", "year": 1923,
     "collection": ["inlibrary", "printdisabled"], "access-restricted-item": "true",
     "format": ["LCP Encrypted PDF", "DjVuTXT"]},
    {"identifier": "user-upload-1", "title": "狂人日記 (scan)", "collection": ["opensource"],
     "rights": "Uploader says: public domain", "format": ["Image Container PDF", "Item Tile"]},
]}}


class Fetcher:
    """Answers by URL shape; records (url, respect_robots, scope_prefix)."""

    def __init__(self, **routes):
        self.routes = {"wikisource": WIKISOURCE, "archive": ARCHIVE, **routes}
        self.calls = []

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None):
        self.calls.append((url, respect_robots, scope_prefix))
        parts = urlsplit(url)
        name = "wikisource" if parts.hostname.endswith("wikisource.org") else "archive"
        payload = self.routes[name]
        if isinstance(payload, Exception):
            raise payload
        return FetchResult(url, json.dumps(payload).encode(), "application/json", 200)


def settings():
    return Settings(provider_timeout_seconds=5)


# ------------------------------------------------------------------ helpers


@pytest.mark.parametrize(("query", "edition"), [("狂人日记", "zh"), ("홍길동전 허균", "ko"),
                                                ("こころ 夏目漱石", "ja"), ("Leviathan Hobbes", "en")])
def test_language_follows_the_query_script(query, edition):
    assert guess_language(query) == edition


def test_archive_query_neutralises_lucene_and_uses_title_fields_for_east_asian_text():
    assert ia_query('Leviathan OR title:(x) *', None, None) == "(Leviathan title x) AND mediatype:(texts)"
    assert ia_query('"social contract" Rousseau', 1700, None) == (
        '("social contract" Rousseau) AND mediatype:(texts) AND year:[1700 TO *]')
    assert ia_query("狂人日記 魯迅", None, 1950) == (
        '((title:("狂人日記") OR creator:("狂人日記")) AND (title:("魯迅") OR creator:("魯迅"))) '
        "AND mediatype:(texts) AND year:[* TO 1950]")
    with pytest.raises(ValueError):
        ia_query('"" ()', None, None)


def test_details_urls_name_an_item():
    assert internet_archive_item("https://archive.org/details/kuangren-riji-1918") == "kuangren-riji-1918"
    assert internet_archive_item("https://archive.org/details/x/page/n5") is None
    assert internet_archive_item("https://evil.example/details/x") is None


def test_file_choice_prefers_the_uploaders_text_and_skips_closed_files():
    files = [{"name": "book_djvu.txt", "format": "DjVuTXT", "source": "derivative"},
             {"name": "book.pdf", "format": "Text PDF", "source": "original"},
             {"name": "book_lcp.pdf", "format": "LCP Encrypted PDF", "source": "derivative"},
             {"name": "secret.txt", "format": "Text", "source": "original", "private": "true"},
             {"name": "../escape.txt", "format": "Text", "source": "original"}]
    assert choose_archive_file(files) == {"name": "book.pdf", "format": "Text PDF", "derived": False}
    assert choose_archive_file(files[:1] + files[2:]) == {"name": "book_djvu.txt", "format": "DjVuTXT",
                                                          "derived": True}
    pdf_last = [{"name": "a.txt", "format": "Text", "source": "original"},
                {"name": "a_text.pdf", "format": "Additional Text PDF", "source": "derivative"}]
    assert choose_archive_file(pdf_last)["name"] == "a.txt"
    assert choose_archive_file(pdf_last, prefer_pdf=True)["name"] == "a_text.pdf"
    assert choose_archive_file(files[2:]) is None


# ------------------------------------------------------------------ search


async def test_search_reads_both_sources_with_their_access_rules():
    fetcher = Fetcher()
    result = await PrimarySources(fetcher, settings()).search("狂人日記")
    wiki_call, archive_call = sorted(fetcher.calls, key=lambda call: "archive" in call[0])
    assert wiki_call[0].startswith("https://zh.wikisource.org/w/api.php?")
    assert wiki_call[1:] == (False, "https://zh.wikisource.org/w/api.php")  # API rules, exact prefix
    assert parse_qs(urlsplit(wiki_call[0]).query)["list"] == ["search"]
    assert archive_call[0].startswith("https://archive.org/advancedsearch.php?") and archive_call[1:] == (True, None)
    assert result["language"] == "zh" and result["language_guessed"] is True
    wiki = [r for r in result["results"] if r["source"] == "wikisource"]
    assert wiki[0]["read_url"] == "https://zh.wikisource.org/wiki/" + quote("狂人日記")
    assert wiki[1]["read_url"].endswith("/wiki/" + quote("吶喊") + "/" + quote("狂人日記"))
    assert wiki[0]["snippet"] == "狂人日記 某君昆仲 & 今隱其名" and wiki[0]["read_with"] == "scrape_url"
    archive = {r["id"]: r for r in result["results"] if r["source"] == "internet_archive"}
    first = archive["kuangren-riji-1918"]
    assert first["read_url"] == "https://archive.org/details/kuangren-riji-1918" and first["date"] == "1918-05-15"
    assert first["license_url"].endswith("/publicdomain/mark/1.0/") and first["rights"] is None
    assert archive["nahan-lending"]["unavailable"] == "lending_only" and archive["nahan-lending"]["read_url"] is None
    upload = archive["user-upload-1"]
    assert upload["community_upload"] is True and upload["unavailable"] == "no_text_file"
    assert upload["rights"] == "Uploader says: public domain"  # passed through, not judged
    wiki_status = result["source_status"]["wikisource"]
    assert (wiki_status["edition"], wiki_status["status"], wiki_status["count"], wiki_status["total"]) == (
        "zh", "ok", 2, 2)
    assert result["source_status"]["internet_archive"]["fields"] == "title, creator"
    notes = " ".join(result["notes"])
    assert "chosen from the query's script" in notes and "lending_only" in notes and "OCR" in notes
    assert "simplified and traditional" in notes and result["warnings"] == []


async def test_rate_limits_cool_down_without_hiding_the_other_source():
    clock = [100.0]
    fetcher = Fetcher(wikisource=CrawlerNetworkError("busy", status_code=429))
    tool = PrimarySources(fetcher, settings(), clock=lambda: clock[0])
    first = await tool.search("Leviathan", language="en")
    assert first["source_status"]["wikisource"]["status"] == "rate_limited"
    assert first["source_status"]["wikisource"]["retry_after_seconds"] == 60
    assert first["warnings"] == ["wikisource: rate_limited"]
    assert first["source_status"]["internet_archive"]["status"] == "ok"
    clock[0] += 10
    calls = len(fetcher.calls)
    second = await tool.search("Leviathan", sources=["wikisource"], language="en")
    assert second["source_status"]["wikisource"]["status"] == "cooling_down" and len(fetcher.calls) == calls
    clock[0] += 60
    third = await tool.search("Leviathan", sources=["wikisource"], language="en")
    assert third["source_status"]["wikisource"]["retry_after_seconds"] == 120  # doubled


async def test_robots_refusal_and_unknown_payloads_are_reported():
    fetcher = Fetcher(archive=CrawlerNetworkError("robots.txt disallows this URL."), wikisource={"error": {}})
    result = await PrimarySources(fetcher, settings()).search("Leviathan")
    assert result["source_status"]["internet_archive"]["status"] == "robots_disallowed"
    assert result["source_status"]["wikisource"]["status"] == "invalid_response"
    assert result["results"] == []


async def test_year_filters_note_and_regex_search_is_dropped():
    fetcher = Fetcher()
    result = await PrimarySources(fetcher, settings()).search("insource:/x+/ Hobbes", language="en",
                                                              year_from=1600, year_to=1700)
    wiki_url = next(url for url, *_ in fetcher.calls if "wikisource" in url)
    assert "insource" not in parse_qs(urlsplit(wiki_url).query)["srsearch"][0]
    archive_url = next(url for url, *_ in fetcher.calls if "archive.org" in url)
    assert "year:[1600 TO 1700]" in parse_qs(urlsplit(archive_url).query)["q"][0]
    assert any("Internet Archive only" in note for note in result["notes"])


@pytest.mark.parametrize("kwargs", [{"query": ""}, {"query": "x", "sources": ["gutenberg"]},
                                    {"query": "x", "language": "xx"}, {"query": "x", "limit": 31},
                                    {"query": "x", "year_from": 1900, "year_to": 1800},
                                    {"query": "x", "sources": []}])
async def test_input_limits(kwargs):
    fetcher = Fetcher()
    with pytest.raises(ValueError):
        await PrimarySources(fetcher, settings()).search(**kwargs)
    assert fetcher.calls == []


# ------------------------------------------------------------------ reading an Internet Archive item


METADATA = {"metadata": {"identifier": "kuangren-riji-1918", "title": "狂人日記",
                         "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
            "files": [{"name": "狂人日記_djvu.txt", "format": "DjVuTXT", "source": "derivative"},
                      {"name": "狂人日記.pdf", "format": "Image Container PDF", "source": "original"}]}
TEXT = "某君昆仲，今隱其名，皆余昔日在中學時良友。".encode()


class ItemFetcher:
    def __init__(self, metadata=METADATA):
        self.metadata, self.calls = metadata, []

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None):
        clean = normalize_url(url)
        self.calls.append((clean, respect_robots))
        if clean == "https://archive.org/metadata/kuangren-riji-1918":
            return FetchResult(clean, json.dumps(self.metadata).encode(), "application/json", 200)
        if clean == normalize_url("https://archive.org/download/kuangren-riji-1918/" + quote("狂人日記_djvu.txt")):
            return FetchResult("https://dn1.ca.archive.org/0/items/x.txt", TEXT, "text/plain; charset=utf-8", 200)
        raise CrawlerNetworkError("not found", status_code=404)

    async def aclose(self):
        pass


async def test_scrape_url_reads_an_items_open_text_and_marks_derived_ocr(tmp_path):
    fetcher = ItemFetcher()
    service = CrawlerService(Settings(db_path=tmp_path / "a.db"), fetcher=fetcher)
    page = await service.scrape_url("https://archive.org/details/kuangren-riji-1918")
    assert "某君昆仲" in page["markdown"] and page["title"] == "狂人日記"
    assert page["title_provenance"] == "internet_archive_metadata"
    assert page["item_url"] == "https://archive.org/details/kuangren-riji-1918"
    assert page["source_file"] == {"name": "狂人日記_djvu.txt", "format": "DjVuTXT", "derived": True}
    assert page["license_url"].endswith("/mark/1.0/")
    assert any("not proofread" in warning for warning in page["warnings"])
    assert all(respect for _, respect in fetcher.calls)  # archive.org requests keep robots.txt
    await service.scrape_url("https://archive.org/details/kuangren-riji-1918")
    assert [url for url, _ in fetcher.calls].count("https://archive.org/metadata/kuangren-riji-1918") == 1
    await service.aclose()


async def test_lending_items_are_never_downloaded(tmp_path):
    fetcher = ItemFetcher({**METADATA, "metadata": {**METADATA["metadata"], "access-restricted-item": "true"}})
    service = CrawlerService(Settings(db_path=tmp_path / "a.db"), fetcher=fetcher)
    with pytest.raises(ValueError, match="lending-only"):
        await service.scrape_url("https://archive.org/details/kuangren-riji-1918")
    assert [url for url, _ in fetcher.calls] == ["https://archive.org/metadata/kuangren-riji-1918"]
    with pytest.raises(ValueError, match="use mode auto or static"):
        await service.scrape_url("https://archive.org/details/kuangren-riji-1918", mode="dynamic")
    await service.aclose()


# ------------------------------------------------------------------ operator contact in the User-Agent


async def test_contact_goes_only_to_wikimedia_and_archive_hosts():
    seen = {}

    def handler(request):
        seen[request.headers["host"]] = request.headers["user-agent"]
        return httpx.Response(404 if request.url.path == "/robots.txt" else 200, text="ok")

    async with make_fetcher(handler, operator_contact="https://example.org/crawler-contact") as fetcher:
        for url in ("https://zh.wikisource.org/wiki/A", "https://archive.org/details/x", "https://example.com/a"):
            await fetcher.fetch(url)
    assert seen["zh.wikisource.org"] == seen["archive.org"] == (
        "LocalResearchCrawler/0.3 (+personal-study-use; https://example.org/crawler-contact)")
    assert seen["example.com"] == USER_AGENT
    seen.clear()
    async with make_fetcher(handler) as fetcher:
        await fetcher.fetch("https://zh.wikisource.org/wiki/A")
    assert seen["zh.wikisource.org"] == USER_AGENT  # nothing is added without the setting


@pytest.mark.parametrize("value", ["not a contact", "http://example.org/", "a@b", "x" * 250 + "@example.org",
                                   "me@example.org) evil/1.0 ("])
def test_contact_must_be_an_email_or_https_url(value, monkeypatch):
    with pytest.raises(ValueError, match="CRAWLER_CONTACT"):
        contact_user_agent(value)
    monkeypatch.setenv("CRAWLER_CONTACT", value)
    with pytest.raises(ValueError, match="CRAWLER_CONTACT"):
        Settings.from_env()
