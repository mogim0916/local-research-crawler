from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers.eric import EricProvider
from local_crawler.scholarly import _normalize_record

FIXTURES = Path(__file__).parent / "fixtures" / "scholarly_apis"


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeFetcher:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None):
        self.calls.append({"url": url, "respect_robots": respect_robots, "scope": scope_prefix})
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(content=item, status_code=200)


class Clock:
    def __init__(self):
        self.now = 500.0
        self.slept: list[float] = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def provider(fetcher, clock=None):
    clock = clock or Clock()
    return EricProvider(fetcher, clock=clock, sleep=clock.sleep)


def search_param(fetcher, index=0):
    return parse_qs(urlsplit(fetcher.calls[index]["url"]).query)["search"][0]


def http_error(code):
    return CrawlerNetworkError(f"HTTP {code} while fetching resource.",
                               url="https://api.ies.ed.gov/eric/?search=x", status_code=code)


async def test_search_maps_records_and_full_text_candidates_only_when_authorized():
    fetcher = FakeFetcher(load("eric_search.json"))
    envelope = await provider(fetcher).search("reading instruction", limit=10)
    call = fetcher.calls[0]
    query = parse_qs(urlsplit(call["url"]).query)
    assert call["respect_robots"] is False and call["scope"] == "https://api.ies.ed.gov/eric/"
    assert urlsplit(call["url"]).path == "/eric/" and query["format"] == ["json"]
    assert query["rows"] == ["10"]
    assert {"title", "author", "publicationdateyear", "source", "description", "peerreviewed",
            "e_fulltextauth", "url", "id"} <= set(query["fields"][0].split(","))
    assert query["search"] == ["reading AND instruction"]  # the API ORs plain words
    assert envelope["status"] == "ok" and envelope["total_matches"] == 183
    assert envelope["warnings"] == ["ERIC omitted 1 malformed or filter-mismatched records."]
    article, report, flagless, outside = envelope["results"]
    assert article["id"] == "eric:EJ9000001"
    # HTML entities decode; the source wording is otherwise untouched.
    assert article["title"] == 'Teachers\' Views of "Science of Reading" Instruction'
    assert article["abstract"] == "This synthetic abstract mentions p < .05 and a 2 & 3 grade comparison."
    assert article["authors"] == ["Duke, Example K.", "Ward, Test A.", "Pearson, Sample D."]
    assert article["doi"] == "10.1002/trtr.9999" and article["year"] == 2021
    assert article["landing_url"] == "https://doi.org/10.1002/trtr.9999"
    assert article["eric_url"] == "https://eric.ed.gov/?id=EJ9000001"
    assert article["work_type"] == "journal-article" and article["peer_reviewed"] is True
    assert article["venue"] == "Reading Teacher" and article["citation"].startswith("v74 n6")
    assert article["fulltext_urls"] == [] and article["open_access"] is None
    assert report["work_type"] == "report" and report["peer_reviewed"] is False
    assert report["landing_url"] == "https://eric.ed.gov/?id=ED900002" and report["doi"] is None
    assert report["fulltext_urls"] == [{
        "url": "https://files.eric.ed.gov/fulltext/ED900002.pdf", "format": "pdf",
        "source": "eric", "access": "open"}]
    assert report["open_access"] is True
    assert flagless["peer_reviewed"] is None and flagless["open_access"] is True
    assert outside["year"] == 1999


async def test_year_and_open_access_filters_use_the_documented_search_syntax():
    fetcher = FakeFetcher(load("eric_search.json"))
    envelope = await provider(fetcher).search("reading", year_from=2018, year_to=2021,
                                             open_access_only=True)
    assert search_param(fetcher) == "(reading) AND publicationdateyear:[2018 TO 2021] AND e_fulltextauth:1"
    assert [r["id"] for r in envelope["results"]] == ["eric:ED900002", "eric:EJ9000003"]
    assert all(r["open_access"] is True and 2018 <= r["year"] <= 2021 for r in envelope["results"])
    fetcher = FakeFetcher(load("eric_search.json"))
    await provider(fetcher).search("reading", year_from=2022)
    assert "publicationdateyear:[2022 TO *]" in search_param(fetcher)
    fetcher = FakeFetcher(load("eric_search.json"))
    await provider(fetcher).search("reading", year_to=1990)
    assert "publicationdateyear:[* TO 1990]" in search_param(fetcher)


async def test_explicit_solr_syntax_is_passed_through_unchanged():
    for query in ('title:"reading comprehension"', 'reading AND (writing OR spelling)', 'author:Smith'):
        fetcher = FakeFetcher(load("eric_search.json"))
        await provider(fetcher).search(query)
        assert search_param(fetcher) == query


@pytest.mark.parametrize("kwargs", [
    {"query": " "}, {"query": "a\x00"}, {"query": "ok", "limit": 51}, {"query": "ok", "limit": True},
    {"query": "ok", "year_from": 2021, "year_to": 2000}, {"query": "ok", "open_access_only": 1}])
async def test_invalid_arguments_raise_before_any_request(kwargs):
    fetcher = FakeFetcher(b"{}")
    with pytest.raises(ValueError):
        await provider(fetcher).search(**kwargs)
    assert fetcher.calls == []


async def test_syntax_error_retries_once_with_plain_words_and_reports_it():
    fetcher = FakeFetcher(load("eric_syntax_error.json"), load("eric_search.json"))
    envelope = await provider(fetcher).search('title:("reading', limit=3)
    assert len(fetcher.calls) == 2
    assert search_param(fetcher, 1) == "title AND reading"
    assert envelope["status"] == "ok" and envelope["results"]
    assert any("plain words" in w for w in envelope["warnings"])
    assert "Solr" not in json.dumps(envelope) and "ParseException" not in json.dumps(envelope)


async def test_unrecoverable_syntax_error_is_an_error_without_parser_text():
    fetcher = FakeFetcher(load("eric_syntax_error.json"))
    envelope = await provider(fetcher).search("((")
    assert envelope["status"] == "error" and envelope["errors"][0]["code"] == "invalid_query"
    assert len(fetcher.calls) == 1  # nothing searchable remains, so no second request
    assert "solr" not in json.dumps(envelope).lower()


async def test_http_failures_map_to_sanitized_codes_with_cooldown():
    clock = Clock()
    fetcher = FakeFetcher(http_error(503), load("eric_search.json"))
    eric = provider(fetcher, clock)
    envelope = await eric.search("reading")
    assert envelope["status"] == "error"
    assert envelope["errors"][0] == {"provider": "eric", "code": "upstream_unavailable",
                                     "status_code": 503, "retryable": True}
    assert "api.ies.ed.gov" not in json.dumps(envelope)
    cooling = await eric.search("reading")
    assert cooling["errors"][0]["code"] == "cooling_down" and len(fetcher.calls) == 1
    clock.now += 31
    assert (await eric.search("reading"))["status"] == "ok"
    for exc, code in ((http_error(429), "rate_limited"), (http_error(404), "request_rejected"),
                      (RuntimeError("secret detail"), "network_error")):
        envelope = await provider(FakeFetcher(exc)).search("reading")
        assert envelope["errors"][0]["code"] == code and "secret" not in json.dumps(envelope)


async def test_bad_bodies_are_errors_not_empty_results():
    for body, code in ((b"<html>", "invalid_response"), (b"x" * (10 * 1024 * 1024 + 1),
                                                          "invalid_or_oversized_response")):
        envelope = await provider(FakeFetcher(body)).search("reading")
        assert envelope["status"] == "error" and envelope["errors"][0]["code"] == code
    envelope = await provider(FakeFetcher(b'{"response": {"docs": "x"}}')).search("reading")
    assert envelope["status"] == "error"
    envelope = await provider(FakeFetcher(b'{"response": {"numFound": 0, "docs": []}}')).search("zzz")
    assert envelope["status"] == "ok" and envelope["results"] == []


async def test_requests_are_spaced_one_second_apart():
    clock = Clock()
    eric = provider(FakeFetcher(load("eric_search.json")), clock)
    await eric.search("one")
    await eric.search("two")
    assert clock.slept[0] == pytest.approx(1.0)


async def test_resolve_by_eric_number_and_doi_requires_exact_agreement():
    body = json.dumps({"response": {"numFound": 1, "docs": [json.loads(load("eric_search.json"))["response"]["docs"][0]]}}).encode()
    fetcher = FakeFetcher(body)
    envelope = await provider(fetcher).resolve("ej9000001")
    assert search_param(fetcher) == "id:EJ9000001"
    assert envelope["results"][0]["provenance"][0]["resolved_identifier"] == "eric:EJ9000001"
    fetcher = FakeFetcher(body)
    envelope = await provider(fetcher).resolve("doi:10.1002/TRTR.9999")
    assert search_param(fetcher) == 'url:"10.1002/trtr.9999"'
    assert [r["id"] for r in envelope["results"]] == ["eric:EJ9000001"]
    # A text match for a different DOI must not be returned as the requested work.
    envelope = await provider(FakeFetcher(body)).resolve("doi:10.1002/trtr.1111")
    assert envelope["status"] == "ok" and envelope["results"] == []
    for bad in ("hello", "EJ12", "https://example.org/x"):
        with pytest.raises(ValueError):
            await provider(FakeFetcher(body)).resolve(bad)


async def test_envelope_feeds_scholarly_normalization():
    envelope = await provider(FakeFetcher(load("eric_search.json"))).search("reading")
    article, report = (_normalize_record(r, "eric") for r in envelope["results"][:2])
    assert article["doi"] == "10.1002/trtr.9999" and article["identifiers"] == {"doi": "10.1002/trtr.9999"}
    assert article["work_type"] == "journal-article" and article["year"] == 2021
    assert article["sources"] == ["eric"] and article["open_access"] is None
    assert report["doi"] is None and report["identifiers"] == {}
    assert report["open_access"] is True and report["fulltext_urls"][0]["access"] == "open"
    assert report["fulltext_urls"][0]["url"].startswith("https://files.eric.ed.gov/fulltext/")
    assert report["landing_url"] == "https://eric.ed.gov/?id=ED900002"
    assert report["is_component"] is False and report["peer_reviewed"] is False
