"""Literal IA metadata search cannot infer originals, rights or unsupported types."""

import asyncio
import json
from types import SimpleNamespace
import unicodedata
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler import primary_archive as primary
from local_crawler.network import CrawlerNetworkError
from local_crawler.primary_filters import PRIMARY_LANGUAGE_VALUES
from local_crawler.providers.pubmed import _RequestGate


@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    monkeypatch.setattr(primary, "_ARCHIVE_GATE", _RequestGate(0, cooldown=60, clock=lambda: 0.0))


class Fetcher:
    def __init__(self, payload, status=200):
        self.payload, self.status, self.calls = payload, status, []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.payload, Exception):
            raise self.payload
        content = self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()
        return SimpleNamespace(content=content, status_code=self.status)


def record(**extra):
    return {"identifier": "historical-letter.1910", "title": "A <i>letter</i>",
            "creator": ["Kim, A", "Lee, B"], "date": "1910-02-03T00:00:00Z",
            "description": ["Do not assume public domain."], "language": ["kor"],
            "mediatype": "texts", "rights": "Permission required.",
            "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
            "collection": ["example"], "access-restricted-item": "true", **extra}


def page(*rows, total=None, start=0):
    return {"responseHeader": {"status": 0}, "response": {
        "numFound": len(rows) if total is None else total, "start": start, "docs": list(rows)}}


async def test_fixed_api_scope_escaped_query_filters_and_metadata_boundary():
    fetcher = Fetcher(page(record(), total=2))
    query = unicodedata.normalize("NFD", "조선") + ' letter OR mediatype:audio "*" &rows=999'
    value = await primary.InternetArchive(fetcher).search(query, limit=1, language="한국어",
                                                         year_from=1900, year_to=1920)
    assert len(fetcher.calls) == 1
    url, kwargs = fetcher.calls[0]
    assert kwargs == {"respect_robots": False, "scope_prefix": primary.ARCHIVE_API}
    params = parse_qs(urlsplit(url).query)
    assert params["rows"] == ["1"] and params["page"] == ["1"] and params["output"] == ["json"]
    assert set(params["fl[]"]) == set(primary._FIELDS)
    assert params["q"] == [
        '("조선" AND "letter" AND "OR" AND "mediatype\\:audio" AND "\\"\\*\\"" AND "\\&rows=999")'
        ' AND mediatype:texts AND (language:kor OR language:ko OR language:korean)'
        ' AND date:[1900-01-01 TO 1920-12-31]']
    assert "sort" not in params and "sort[]" not in params
    assert value["status"] == "ok" and value["has_more"] is True
    assert value["next_page"] is None and value["metadata_only"] is True
    assert value["full_text_read"] is False
    row = value["results"][0]
    assert row["title"] == "A letter" and row["year"] == 1910
    assert row["description"] == ["Do not assume public domain."]
    assert row["landing_url"] == "https://archive.org/details/historical-letter.1910"
    assert row["metadata_url"] == "https://archive.org/metadata/historical-letter.1910"
    assert row["access_restricted"] is True and row["rights"] == ["Permission required."]
    assert row["fulltext_urls"] == [] and row["license"] is None and row["open_access"] is None
    assert row["primary_source_verified"] is False and row["provenance"]["license_verified"] is False


@pytest.mark.parametrize("value", ["ko", "kor", "korean", "KOREAN", "한국어",
                                    unicodedata.normalize("NFD", "한국어")])
async def test_korean_aliases_keep_original_query(value):
    fetcher = Fetcher(page())
    result = await primary.InternetArchive(fetcher).search("조선의 역사", language=value)
    assert result["language"] == "korean" and result["query"] == "조선의 역사"
    assert "(language:kor OR language:ko OR language:korean)" in parse_qs(urlsplit(fetcher.calls[0][0]).query)["q"][0]


@pytest.mark.parametrize("value,expected", [("en", "language:eng OR language:en OR language:english"),
    ("fr", "language:fre OR language:fra OR language:fr OR language:french"),
    ("zh", "language:chi OR language:zho OR language:zh OR language:chinese")])
async def test_static_language_alias_groups(value, expected):
    fetcher = Fetcher(page())
    await primary.InternetArchive(fetcher).search("history", language=value)
    assert expected in parse_qs(urlsplit(fetcher.calls[0][0]).query)["q"][0]


@pytest.mark.parametrize("material", [None, "text", "texts", "book"])
async def test_text_material_filter_is_broad_and_book_not_certified(material):
    fetcher = Fetcher(page())
    value = await primary.InternetArchive(fetcher).search("history", material_type=material)
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["q"] == ['("history") AND mediatype:texts']
    assert value["status"] == "empty"
    if material == "book":
        assert "book classification is not verified" in str(value["warnings"])


@pytest.mark.parametrize("material", ["manuscript", "manuscript/mixed material", "newspaper", "map",
                                       "photo", "photo/print/drawing", "audio", "audio recording", "sound recording"])
async def test_unsupported_material_is_explicit_without_request(material):
    fetcher = Fetcher(page())
    value = await primary.InternetArchive(fetcher).search("x", material_type=material)
    assert value["status"] == "unsupported_filter"
    assert value["errors"][0]["code"] == "unsupported_filter" and fetcher.calls == []
    assert value["attempted"] is False


@pytest.mark.parametrize("kwargs", [
    {"query": ""}, {"query": "x" * 501}, {"query": "x\n"}, {"query": []},
    {"query": "x", "limit": 21}, {"query": "x", "limit": True},
    {"query": "x", "year_from": True}, {"query": "x", "year_from": 999},
    {"query": "x", "year_to": 2101}, {"query": "x", "year_from": 2000, "year_to": 1900},
    {"query": "x", "language": "en OR *:*"}, {"query": "x", "language": ["en"]},
    {"query": "x", "material_type": "texts OR audio"},
])
async def test_bad_inputs_never_send_request(kwargs):
    fetcher = Fetcher(page())
    with pytest.raises(ValueError):
        await primary.InternetArchive(fetcher).search(**kwargs)
    assert fetcher.calls == []


@pytest.mark.parametrize("term,escaped", [
    ('"', '\\"'), ("\\", "\\\\"), ("*:*", "\\*\\:\\*"), ("(a)", "\\(a\\)"),
    ("[a]", "\\[a\\]"), ("{a}", "\\{a\\}"), ("a~2^3", "a\\~2\\^3"),
    ("a||b&&c", "a\\|\\|b\\&\\&c"), ("NOT", "NOT"), ("+foo-bar!", "\\+foo\\-bar\\!"),
])
def test_lucene_reserved_operators_are_inside_escaped_literals(term, escaped):
    assert primary._literal_query(term) == '"' + escaped + '"'


@pytest.mark.parametrize("identifier", [".", "..", "../secret", "a/b", "a%2fb", "a?foo", "a#foo",
    "https://evil.test/", "a\\b", "한글", "a" * 101, None, True, "a b"])
async def test_invalid_identifier_cannot_create_links(identifier):
    value = await primary.InternetArchive(Fetcher(page(record(identifier=identifier)))).search("x")
    assert value["status"] == "partial" and value["results"] == []


@pytest.mark.parametrize("identifier", ["a", "Ab.09_-", "a" * 100])
async def test_valid_identifier_only_creates_known_links(identifier):
    fetcher = Fetcher(page(record(identifier=identifier, url="https://evil.test/", files=[{
        "name": "evil.txt", "url": "https://evil.test/evil.txt"}])))
    row = (await primary.InternetArchive(fetcher).search("x"))["results"][0]
    assert row["landing_url"] == "https://archive.org/details/" + identifier
    assert row["fulltext_urls"] == [] and len(fetcher.calls) == 1


@pytest.mark.parametrize("url", ["javascript:alert(1)", "http://127.0.0.1/license", "https://localhost/license",
    "https://creativecommons.org.evil.test/license", "https://name:secret@creativecommons.org/license"])
async def test_unsafe_license_metadata_is_not_linked(url):
    row = (await primary.InternetArchive(Fetcher(page(record(licenseurl=url)))).search("x"))["results"][0]
    assert row["licenseurl"] == [] and row["license"] is None


@pytest.mark.parametrize("raw,expected", [("true", True), ("false", False), (False, False), (1, None), (None, None)])
async def test_restriction_is_not_inferred_from_missing_metadata(raw, expected):
    row = (await primary.InternetArchive(Fetcher(page(record(**{"access-restricted-item": raw})))).search("x"))["results"][0]
    assert row["access_restricted"] is expected and row["open_access"] is None


async def test_normal_empty_differs_from_malformed_structure_or_wrong_media():
    result = await primary.InternetArchive(Fetcher(page())).search("x")
    assert result["status"] == "empty" and result["pagination_known"] and result["errors"] == []
    for payload in [{}, {"response": {}}, {"response": {"docs": {}}}, {"responseHeader": {"status": 3}}]:
        result = await primary.InternetArchive(Fetcher(payload)).search("x")
        assert result["status"] == "error" and result["results"] == []
    result = await primary.InternetArchive(Fetcher(page(record(mediatype="audio")))).search("x")
    assert result["status"] == "partial" and result["results"] == []


async def test_live_http_200_query_error_is_sanitized_rejection_not_invalid_records():
    fetcher = Fetcher({"error": "a key-value pair is malformed (intended key tentatively identified as 1900-12-31T23) secret-value"})
    result = await primary.InternetArchive(fetcher).search("x", year_to=1900)
    assert result["status"] == "error" and result["results"] == []
    assert result["errors"][0]["code"] == "request_rejected"
    assert result["errors"][0]["retryable"] is False
    assert "secret-value" not in str(result) and "1900-12-31T23" not in str(result)
    query = parse_qs(urlsplit(fetcher.calls[0][0]).query)["q"][0]
    assert query == '("x") AND mediatype:texts AND date:[1000-01-01 TO 1900-12-31]'
    assert len(fetcher.calls) == 1


@pytest.mark.parametrize("payload", [b"[]", b"{invalid", b"<html>ordinary page</html>", b"",
                                     b"x" * (5 * 1024 * 1024 + 1)],
                         ids=["array", "malformed", "html", "empty", "oversized"])
async def test_invalid_json_or_size_cannot_claim_empty(payload):
    value = await primary.InternetArchive(Fetcher(payload)).search("x")
    assert value["status"] == "error" and value["errors"][0]["code"] == "invalid_response"


@pytest.mark.parametrize("payload,status,code", [
    (CrawlerNetworkError("secret-value", status_code=429), 200, "rate_limited"),
    ({}, 429, "rate_limited"), ({}, 413, "http_error"), ({}, 403, "http_error"), ({}, 503, "http_error"),
    (CrawlerNetworkError("secret-value"), 200, "network_error"),
])
async def test_http_network_and_cooldown_failures_are_sanitized(payload, status, code):
    fetcher = Fetcher(payload, status)
    value = await primary.InternetArchive(fetcher).search("x")
    assert value["status"] == "error" and value["errors"][0]["code"] == code
    assert "secret-value" not in str(value) and len(fetcher.calls) == 1
    if code == "rate_limited":
        other = Fetcher(page())
        second = await primary.InternetArchive(other).search("x")
        assert second["errors"][0]["code"] == "cooling_down" and other.calls == []
        assert value["attempted"] is True and second["attempted"] is False
        assert 59 <= second["errors"][0]["retry_after_seconds"] <= 60
    elif status == 413:
        assert value["errors"][0]["status_code"] == 413 and value["errors"][0]["retryable"] is False


async def test_queued_request_sees_429_before_lock_releases():
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowFetcher(Fetcher):
        async def fetch(self, url, **kwargs):
            entered.set()
            await release.wait()
            return await super().fetch(url, **kwargs)

    first = asyncio.create_task(primary.InternetArchive(SlowFetcher({}, 429)).search("x"))
    await entered.wait()
    other = Fetcher(page())
    second = asyncio.create_task(primary.InternetArchive(other).search("x"))
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second)
    assert [result["errors"][0]["code"] for result in results] == ["rate_limited", "cooling_down"]
    assert other.calls == []


@pytest.mark.parametrize("total,start", [(0, 0), (1, 1), (True, 0), (None, 0), (1, True)])
async def test_bad_pagination_is_partial_without_traversal(total, start):
    payload = page(record(), start=start)
    payload["response"]["numFound"] = total
    fetcher = Fetcher(payload)
    result = await primary.InternetArchive(fetcher).search("x")
    assert result["status"] == "partial" and result["pagination_known"] is False
    assert result["has_more"] is None and len(fetcher.calls) == 1


async def test_excess_rows_are_bounded_and_deduplication_retains_provider_order():
    fetcher = Fetcher(page(record(), record(identifier="second")))
    result = await primary.InternetArchive(fetcher).search("x", limit=1)
    assert result["status"] == "partial" and len(result["results"]) == 1
    assert result["returned_records"] == 2 and result["pagination_known"] is False
    fetcher = Fetcher(page(record(), record(), record(identifier="last")))
    result = await primary.InternetArchive(fetcher).search("x")
    assert [row["identifiers"]["internetarchive"] for row in result["results"]] == ["historical-letter.1910", "last"]


async def test_one_sided_dates_and_conservative_spacing(monkeypatch):
    ticks, sleeps = [0.0], []

    async def sleep(seconds):
        sleeps.append(seconds)
        ticks[0] += seconds

    gate = _RequestGate(1.0, cooldown=60, clock=lambda: ticks[0], sleep=sleep)
    monkeypatch.setattr(primary, "_ARCHIVE_GATE", gate)
    fetcher = Fetcher(page())
    await primary.InternetArchive(fetcher).search("first", year_from=1900)
    await primary.InternetArchive(fetcher).search("second", year_to=1910)
    queries = [parse_qs(urlsplit(call[0]).query)["q"][0] for call in fetcher.calls]
    assert "date:[1900-01-01 TO 2100-12-31]" in queries[0]
    assert "date:[1000-01-01 TO 1910-12-31]" in queries[1]
    assert sleeps == [1.0]


@pytest.mark.parametrize("alias,canonical", [
    (alias, canonical) for canonical, aliases in PRIMARY_LANGUAGE_VALUES.items() for alias in aliases
])
async def test_every_shared_language_alias_matches_archive_filter(alias, canonical):
    fetcher = Fetcher(page())
    result = await primary.InternetArchive(fetcher).search("original query", language=alias)
    query = parse_qs(urlsplit(fetcher.calls[0][0]).query)["q"][0]
    expected = " OR ".join("language:" + value for value in PRIMARY_LANGUAGE_VALUES[canonical])
    assert "(" + expected + ")" in query
    assert result["language"] == canonical and result["attempted"] is True
