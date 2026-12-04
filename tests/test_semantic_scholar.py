from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers.semantic_scholar import SemanticScholarProvider
from local_crawler.scholarly import _normalize_record

FIXTURES = Path(__file__).parent / "fixtures" / "scholarly_apis"
SECRET = "s2-SECRET-key-0123456789"


def load(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class FakeFetcher:
    """Plain SafeFetcher.fetch shape; no keyed header method (like the current network.py)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None):
        self.calls.append({"url": url, "respect_robots": respect_robots, "scope": scope_prefix,
                           "headers": {}})
        return self._next()

    def _next(self):
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(content=item, status_code=200)


class KeyedFetcher(FakeFetcher):
    async def fetch_api_keyed(self, url, *, header_name, header_value, scope_prefix):
        self.calls.append({"url": url, "respect_robots": None, "scope": scope_prefix,
                           "headers": {header_name: header_value}})
        return self._next()


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def provider(fetcher, key="", **kwargs):
    clock = kwargs.pop("clock", None) or Clock()
    return SemanticScholarProvider(fetcher, api_key=key, clock=clock, sleep=clock.sleep, **kwargs)


def http_error(code):
    return CrawlerNetworkError(f"HTTP {code} while fetching resource.",
                               url=f"https://api.semanticscholar.org/x?key={SECRET}", status_code=code)


async def test_search_maps_fields_ids_and_open_access_candidates():
    fetcher = FakeFetcher(load("semantic_scholar_search.json"))
    envelope = await provider(fetcher).search("adaptive reading-instruction", limit=10)
    call = fetcher.calls[0]
    query = parse_qs(urlsplit(call["url"]).query)
    assert call["respect_robots"] is False and call["scope"] == "https://api.semanticscholar.org/graph/v1/"
    assert query["query"] == ["adaptive reading instruction"]  # documented hyphen quirk
    assert {"title", "abstract", "externalIds", "openAccessPdf", "citationCount",
            "publicationTypes", "publicationDate", "authors", "venue",
            "publicationVenue"} <= set(query["fields"][0].split(","))
    assert envelope["status"] == "ok" and envelope["auth_mode"] == "anonymous"
    assert envelope["total_matches"] == 1832
    assert "Semantic Scholar" in envelope["attribution"]
    first, second, third = envelope["results"]
    assert envelope["warnings"] == ["Semantic Scholar omitted 1 malformed or filter-mismatched records."]
    assert first["doi"] == "10.1234/example.reading.2021"
    assert first["identifiers"] == {
        "semanticscholar": "0123456789abcdef0123456789abcdef01234567",
        "doi": "10.1234/example.reading.2021", "arxiv": "2101.00001", "pmid": "33000001",
        "pmcid": "PMC7000001"}
    assert first["landing_url"] == "https://doi.org/10.1234/example.reading.2021"
    assert first["work_type"] == "review" and first["publication_types"] == ["JournalArticle", "Review"]
    assert first["year"] == 2021 and first["published_at"] == "2021-03-05"
    assert first["citation_count"] == 42 and first["venue"] == "Journal of Example Education"
    assert len(first["authors"]) == 10 and first["authors"][1] == "김연구"
    assert first["authors_truncated"] is True
    assert first["open_access"] is True
    assert first["fulltext_urls"] == [{
        "url": "https://repo.example.org/papers/reading-2021.pdf", "format": "pdf",
        "source": "semanticscholar", "access": "open", "license": "CCBY", "oa_status": "green"}]
    assert "disclaimer" not in json.dumps(first)
    assert second["doi"] == "10.5555/nocase.7" and second["abstract"] is None
    assert second["open_access"] is False and second["fulltext_urls"] == []
    assert second["landing_url"].startswith("https://doi.org/")
    assert third["published_at"] is None and third["year"] == 2023  # impossible date ignored
    assert third["landing_url"].startswith("https://www.semanticscholar.org/paper/")
    assert third["work_type"] == "proceedings-article" and "doi" not in third["identifiers"]


async def test_filters_sent_to_the_api_and_enforced_on_results():
    fetcher = FakeFetcher(load("semantic_scholar_search.json"))
    envelope = await provider(fetcher).search("reading", limit=5, year_from=2020, year_to=2022,
                                             open_access_only=True)
    url = fetcher.calls[0]["url"]
    assert parse_qs(urlsplit(url).query)["year"] == ["2020-2022"]
    assert url.endswith("&openAccessPdf")
    assert [r["identifiers"]["semanticscholar"][:3] for r in envelope["results"]] == ["012"]
    assert all(r["open_access"] is True and 2020 <= r["year"] <= 2022 for r in envelope["results"])
    assert any("filter-mismatched" in w for w in envelope["warnings"])
    for kwargs, expected in (({"year_from": 2018}, "2018-"), ({"year_to": 2015}, "-2015"),
                             ({"year_from": 2019, "year_to": 2019}, "2019")):
        fetcher = FakeFetcher(load("semantic_scholar_search.json"))
        await provider(fetcher).search("reading", **kwargs)
        assert parse_qs(urlsplit(fetcher.calls[0]["url"]).query)["year"] == [expected]


@pytest.mark.parametrize("kwargs", [
    {"query": ""}, {"query": "x\n"}, {"query": "x" * 501}, {"query": "ok", "limit": 0},
    {"query": "ok", "limit": 51}, {"query": "ok", "year_from": 2020, "year_to": 2010},
    {"query": "ok", "open_access_only": "yes"}])
async def test_invalid_search_arguments_raise_before_any_request(kwargs):
    fetcher = FakeFetcher(b"{}")
    with pytest.raises(ValueError):
        await provider(fetcher).search(**kwargs)
    assert fetcher.calls == []


async def test_key_is_sent_only_in_the_x_api_key_header_and_never_returned():
    fetcher = KeyedFetcher(load("semantic_scholar_search.json"))
    envelope = await provider(fetcher, key=SECRET).search("reading")
    call = fetcher.calls[0]
    assert call["headers"] == {"x-api-key": SECRET}
    assert SECRET not in call["url"] and call["scope"] == "https://api.semanticscholar.org/graph/v1/"
    assert envelope["auth_mode"] == "api_key"
    assert SECRET not in json.dumps(envelope, ensure_ascii=False)


async def test_configured_key_without_header_capable_fetcher_is_not_put_in_the_url():
    fetcher = FakeFetcher(load("semantic_scholar_search.json"))
    envelope = await provider(fetcher, key=SECRET).search("reading")
    assert SECRET not in fetcher.calls[0]["url"] and fetcher.calls[0]["headers"] == {}
    assert any("x-api-key" in w and "anonymously" in w for w in envelope["warnings"])
    assert SECRET not in json.dumps(envelope)


@pytest.mark.parametrize("bad", ["has space", "한글", "x" * 1025])
def test_key_must_be_a_plain_ascii_token(bad):
    with pytest.raises(ValueError, match="ASCII token"):
        SemanticScholarProvider(FakeFetcher(b"{}"), api_key=bad)


async def test_rate_limit_is_reported_with_key_hint_and_not_retried():
    clock = Clock()
    fetcher = FakeFetcher(http_error(429), load("semantic_scholar_search.json"))
    sem = provider(fetcher, clock=clock)
    envelope = await sem.search("reading")
    assert envelope["status"] == "error" and envelope["results"] == []
    error, = envelope["errors"]
    assert error["code"] == "rate_limited" and error["status_code"] == 429 and error["retryable"]
    assert "SEMANTIC_SCHOLAR_API_KEY" in error["hint"] and "SEMANTIC_SCHOLAR_API_KEY" in envelope["error"]
    assert len(fetcher.calls) == 1
    # No retry storm: the cooldown answers locally until it has passed.
    again = await sem.search("reading")
    assert again["errors"][0]["code"] == "cooling_down" and again["errors"][0]["retry_after_seconds"] >= 1
    assert len(fetcher.calls) == 1
    clock.now += 61
    recovered = await sem.search("reading")
    assert recovered["status"] == "ok" and len(fetcher.calls) == 2


async def test_failures_are_sanitized_codes_and_never_leak_urls_or_keys():
    cases = [(http_error(503), "upstream_unavailable", 503), (http_error(400), "request_rejected", 400),
             (http_error(403), "invalid_key", 403),
             (CrawlerNetworkError(f"boom {SECRET}", url=f"https://x/?k={SECRET}"), "network_error", None),
             (RuntimeError(f"leak {SECRET}"), "network_error", None)]
    for exc, code, status in cases:
        envelope = await provider(FakeFetcher(exc), key=SECRET).search("reading")
        assert envelope["status"] == "error"
        assert envelope["errors"][0]["code"] == code and envelope["errors"][0]["status_code"] == status
        assert SECRET not in json.dumps(envelope), code
    # Without a key a 403 is just "forbidden" and does not blame a key.
    envelope = await provider(FakeFetcher(http_error(403))).search("reading")
    assert envelope["errors"][0]["code"] == "forbidden"


async def test_unreadable_or_oversized_bodies_are_errors_not_empty_results():
    for body, code in ((b"<html>not json</html>", "invalid_response"),
                       (b"x" * (10 * 1024 * 1024 + 1), "invalid_or_oversized_response")):
        envelope = await provider(FakeFetcher(body)).search("reading")
        assert envelope["status"] == "error" and envelope["errors"][0]["code"] == code
    envelope = await provider(FakeFetcher(b'{"data": "nope"}')).search("reading")
    assert envelope["status"] == "error"
    envelope = await provider(FakeFetcher(b'{"total": 0, "offset": 0}')).search("reading")
    assert envelope["status"] == "ok" and envelope["results"] == []


async def test_requests_are_paced_at_least_one_second_apart():
    clock = Clock()
    sem = provider(FakeFetcher(load("semantic_scholar_search.json")), clock=clock)
    await sem.search("one")
    await sem.search("two")
    assert clock.slept and clock.slept[0] == pytest.approx(1.0)


@pytest.mark.parametrize("identifier,expected", [
    ("doi:10.1234/Example.Reading.2021", "DOI:10.1234/example.reading.2021"),
    ("https://doi.org/10.1234/Example.Reading.2021", "DOI:10.1234/example.reading.2021"),
    ("10.1234/abc", "DOI:10.1234/abc"),
    ("arxiv:2101.00001v3", "ARXIV:2101.00001"),
    ("pmid:33000001", "PMID:33000001"),
    ("33000001", "PMID:33000001"),
    ("pmcid:PMC7000001", "PMCID:7000001"),
    ("0123456789abcdef0123456789abcdef01234567", "0123456789abcdef0123456789abcdef01234567"),
])
async def test_resolve_builds_the_documented_lookup_path(identifier, expected):
    fetcher = FakeFetcher(load("semantic_scholar_paper.json"))
    envelope = await provider(fetcher).resolve(identifier)
    path = urlsplit(fetcher.calls[0]["url"]).path
    assert path == "/graph/v1/paper/" + expected
    assert envelope["status"] == "ok" and len(envelope["results"]) == 1
    assert envelope["results"][0]["provenance"][0]["resolved_identifier"] == expected


async def test_resolve_not_found_is_an_empty_ok_and_bad_identifiers_raise():
    envelope = await provider(FakeFetcher(http_error(404))).resolve("doi:10.1234/missing")
    assert envelope["status"] == "ok" and envelope["results"] == []
    assert "No matching" in envelope["warnings"][0]
    for bad in ("not an id", "doi:10.12/x", "https://example.org/paper", "10.1234/../x"):
        with pytest.raises(ValueError):
            await provider(FakeFetcher(b"{}")).resolve(bad)


async def test_envelope_feeds_scholarly_normalization():
    """Interface compatibility with scholarly._normalize_record (import only)."""
    fetcher = FakeFetcher(load("semantic_scholar_paper.json"))
    envelope = await provider(fetcher).resolve("doi:10.1234/example.reading.2021")
    record = _normalize_record(envelope["results"][0], "semanticscholar")
    assert record["title"] == "Adaptive reading instruction for multilingual classrooms"
    assert record["doi"] == "10.1234/example.reading.2021"
    assert record["identifiers"] == {"doi": "10.1234/example.reading.2021", "arxiv": "2101.00001v2",
                                     "pmid": "33000001", "pmcid": "PMC7000001"}
    assert record["identifier_aliases"]["arxiv"] == ["2101.00001v2"]
    assert record["year"] == 2021 and record["open_access"] is True
    assert record["fulltext_urls"][0]["access"] == "open" and record["sources"] == ["semanticscholar"]
    assert record["is_component"] is False and record["work_type"] == "review"
    assert record["provenance"][0]["source_engine"] == "semanticscholar"
    assert record["citation_count"] == 42


async def test_consecutive_rate_limits_double_the_cooldown_up_to_ten_minutes():
    clock = Clock()
    fetcher = FakeFetcher(*([http_error(429)] * 6), load("semantic_scholar_search.json"))
    sem = provider(fetcher, clock=clock)
    pauses = []
    for _ in range(6):
        envelope = await sem.search("reading")
        pauses.append(envelope["errors"][0]["retry_after_seconds"])
        clock.now += pauses[-1] + 1
    assert pauses == [60, 120, 240, 480, 600, 600]
    assert (await sem.search("reading"))["status"] == "ok"
    # A success resets the backoff.
    fetcher.responses = [http_error(429), load("semantic_scholar_search.json")]
    assert (await sem.search("reading"))["errors"][0]["retry_after_seconds"] == 60
