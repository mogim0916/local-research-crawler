"""LoC discovery preserves metadata boundaries and safely handles source failures."""

import asyncio
import json
from types import SimpleNamespace
import unicodedata
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler import primary_sources as primary
from local_crawler.network import CrawlerNetworkError
from local_crawler.primary_filters import PRIMARY_LANGUAGE_VALUES, validate_primary_search
from local_crawler.providers.pubmed import _RequestGate


@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    # Exercise cooldown state without depending on the OS clock's tick/rounding.
    monkeypatch.setattr(primary, "_LOC_GATE", _RequestGate(0, cooldown=3600, clock=lambda: 0.0))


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
    return {"id": "http://www.loc.gov/item/1234/", "url": "https://www.loc.gov/item/1234/",
            "title": "A <i>historical</i> letter", "description": ["It does not grant permission."],
            "date": "1910-02-03", "contributor": ["Kim, A"],
            "contributors": [{"Kim, A": "https://www.loc.gov/search/?fa=contributor:kim"},
                             {"Lee, B": "javascript:alert(1)"}],
            "language": ["korean"], "original_format": ["manuscript/mixed material"],
            "online_format": ["image", "pdf"], "access_restricted": False,
            "rights": ["Permission required."], "rights_advisory": ["Contact the rights holder."],
            "image_url": ["https://tile.loc.gov/thumbnail.jpg"],
            "resources": [{"url": "https://www.loc.gov/resource/item/",
                           "image": "https://tile.loc.gov/thumbnail.jpg",
                           "pdf": "https://tile.loc.gov/storage-services/book.pdf",
                           "fulltext_file": "https://tile.loc.gov/storage-services/book.txt",
                           "djvu_text_file": "https://tile.loc.gov/storage-services/book.txt"}],
            **extra}


def page(*rows, total=None, perpage=10, **overrides):
    total = len(rows) if total is None else total
    return {"results": list(rows), "pagination": {
        "of": total, "total": (total + perpage - 1) // perpage, "current": 1,
        "perpage": perpage, "from": 1 if rows else 0, "to": len(rows),
        "next": "https://evil.test/page" if total > len(rows) else None,
        "previous": None, **overrides}}


async def test_exact_request_encoding_nfc_and_metadata_only_files():
    fetcher = Fetcher(page(record(), perpage=1, total=2))
    value = await primary.LibraryOfCongress(fetcher).search(
        unicodedata.normalize("NFD", "편지") + " &c=999", limit=1, language="한국어",
        material_type="manuscript", year_from=1900, year_to=1920)
    assert len(fetcher.calls) == 1
    url, kwargs = fetcher.calls[0]
    assert kwargs == {"respect_robots": False, "scope_prefix": primary.LOC_API}
    params = parse_qs(urlsplit(url).query)
    assert params == {"q": ["편지 &c=999"], "fo": ["json"], "c": ["1"], "sp": ["1"],
                      "at": ["results,pagination"], "dates": ["1900/1920"],
                      "fa": ["language:korean|original-format:manuscript/mixed material"]}
    assert value["status"] == "ok" and value["has_more"] is True
    assert value["next_page"] is None  # Discovery is bounded to one page.
    assert value["metadata_only"] is True and value["full_text_read"] is False
    row = value["results"][0]
    assert row["title"] == "A historical letter"
    assert row["description"] == ["It does not grant permission."]
    assert row["contributors"] == ["Kim, A", "Lee, B"]
    assert row["date"] == "1910-02-03" and row["year"] == 1910
    assert row["rights"] == ["Permission required."]
    assert row["primary_source_verified"] is False and row["open_access"] is None
    assert len(row["fulltext_urls"]) == 2
    assert all(item["requires_robots"] is True and item["access"] == "unknown"
               and item["fulltext_access_verified"] is False for item in row["fulltext_urls"])
    assert "thumbnail" not in str(row["fulltext_urls"])


@pytest.mark.parametrize("alias", ["ko", "KOREAN", "korean", "한국어", unicodedata.normalize("NFD", "한국어")])
async def test_korean_language_aliases_do_not_translate_query(alias):
    fetcher = Fetcher(page())
    value = await primary.LibraryOfCongress(fetcher).search("조선의 편지", language=alias)
    assert value["language"] == "korean" and value["query"] == "조선의 편지"
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["fa"] == ["language:korean"]


@pytest.mark.parametrize("kwargs", [
    {"query": ""}, {"query": "x" * 501}, {"query": "hello\nworld"},
    {"query": "x", "limit": True}, {"query": "x", "limit": 0}, {"query": "x", "limit": 21},
    {"query": "x", "year_from": 999}, {"query": "x", "year_to": 2101},
    {"query": "x", "year_from": True}, {"query": "x", "year_from": 2020, "year_to": 1900},
    {"query": "x", "language": "korean|access-restricted:false"},
    {"query": "x", "language": ["ko"]}, {"query": "x", "material_type": "map|language:english"},
])
async def test_invalid_inputs_never_request(kwargs):
    fetcher = Fetcher({})
    with pytest.raises(ValueError):
        await primary.LibraryOfCongress(fetcher).search(**kwargs)
    assert fetcher.calls == []


@pytest.mark.parametrize("kind,expected", [
    ("book", "book"), ("map", "map"), ("newspaper", "newspaper"),
    ("photo/print/drawing", "photo, print, drawing"), ("audio", "sound recording"),
])
async def test_material_aliases(kind, expected):
    fetcher = Fetcher(page())
    await primary.LibraryOfCongress(fetcher).search("x", material_type=kind)
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["fa"] == ["original-format:" + expected]


@pytest.mark.parametrize("url", [
    "https://loc.gov.evil.test/file.pdf", "https://evil.test/loc.gov/file.pdf",
    "https://name:secret@tile.loc.gov/file.pdf", "https://tile.loc.gov:444/file.pdf",
    "javascript:alert(1)", "http://127.0.0.1/file.pdf", "https://tile.loc.gov\\@evil.test/a",
    "https://tile.loc.gov/has space.pdf",
])
async def test_unsafe_urls_never_become_landing_or_file_candidates(url):
    fetcher = Fetcher(page(record(url=url, resources=[{"pdf": url, "fulltext_file": url}])))
    value = await primary.LibraryOfCongress(fetcher).search("x")
    row = value["results"][0]
    assert row["landing_url"] == "http://www.loc.gov/item/1234/"
    assert row["fulltext_urls"] == [] and len(fetcher.calls) == 1


async def test_scheme_relative_catalogue_and_file_urls_are_official():
    fetcher = Fetcher(page(record(url="//lccn.loc.gov/1234", resources=[{
        "pdf": "//tile.loc.gov/book.pdf", "download_restricted": True}], access_restricted=True)))
    row = (await primary.LibraryOfCongress(fetcher).search("x"))["results"][0]
    assert row["landing_url"] == "https://lccn.loc.gov/1234"
    assert row["fulltext_urls"][0]["download_restricted"] is True
    assert row["fulltext_urls"][0]["access"] == "restricted"


@pytest.mark.parametrize("raw,year,precision", [
    ("1900", 1900, "year"), ("1900-02", 1900, "month"), ("1900-02-28", 1900, "day"),
    ("1900-02-29", None, None), ("ca. 1900", None, None), (None, None, None),
])
async def test_date_is_item_creation_not_invented_publication(raw, year, precision):
    row = (await primary.LibraryOfCongress(Fetcher(page(record(date=raw)))).search("x"))["results"][0]
    assert row["date"] == raw and row["year"] == year and row["date_precision"] == precision
    assert row["provenance"]["publication_date_verified"] is False


async def test_normal_empty_is_distinct_from_invalid_or_missing_results():
    value = await primary.LibraryOfCongress(Fetcher(page())).search("x")
    assert value["status"] == "empty" and value["errors"] == []
    assert value["pagination_known"] and value["has_more"] is False
    value = await primary.LibraryOfCongress(Fetcher({"pagination": {}})).search("x")
    assert value["status"] == "error" and value["errors"][0]["code"] == "invalid_records"


@pytest.mark.parametrize("payload", [b"<html>ordinary page</html>", b"[1]", b"{bad", b"",
                                     b"x" * (5 * 1024 * 1024 + 1)],
                         ids=["html", "array", "malformed", "empty", "oversized"])
async def test_invalid_or_oversized_json_is_not_empty(payload):
    value = await primary.LibraryOfCongress(Fetcher(payload)).search("x")
    assert value["status"] == "error" and value["errors"][0]["code"] == "invalid_response"
    assert primary._LOC_GATE.cooldown_remaining() == 0


@pytest.mark.parametrize("payload,status,code", [
    (CrawlerNetworkError("secret-token", status_code=429), 200, "rate_limited"),
    ({}, 429, "rate_limited"),
    (b"<html>Please solve CAPTCHA secret-token</html>", 200, "blocked_by_source"),
    (b"<html>Access denied secret-token</html>", 403, "blocked_by_source"),
])
async def test_rate_limit_or_html_block_starts_shared_fail_fast_cooldown(payload, status, code):
    fetcher = Fetcher(payload, status)
    first = await primary.LibraryOfCongress(fetcher).search("x")
    second_fetcher = Fetcher(page())
    second = await primary.LibraryOfCongress(second_fetcher).search("x")
    assert first["status"] == "error" and first["errors"][0]["code"] == code
    assert 3590 <= first["errors"][0]["retry_after_seconds"] <= 3600
    assert second["errors"][0]["code"] == "cooling_down"
    assert second_fetcher.calls == [] and "secret-token" not in str(first)


async def test_queued_request_observes_cooldown_before_requesting():
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowFetcher(Fetcher):
        async def fetch(self, url, **kwargs):
            entered.set()
            await release.wait()
            return await super().fetch(url, **kwargs)

    first_fetcher, second_fetcher = SlowFetcher({}, 429), Fetcher(page())
    first = asyncio.create_task(primary.LibraryOfCongress(first_fetcher).search("x"))
    await entered.wait()
    second = asyncio.create_task(primary.LibraryOfCongress(second_fetcher).search("x"))
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second)
    assert [item["errors"][0]["code"] for item in results] == ["rate_limited", "cooling_down"]
    assert second_fetcher.calls == []


@pytest.mark.parametrize("error,code", [
    (CrawlerNetworkError("private-network-details"), "network_error"),
    (CrawlerNetworkError("private-network-details", status_code=503), "http_error"),
    (CrawlerNetworkError("private-network-details", status_code=403), "blocked_by_source"),
])
async def test_sanitized_network_and_http_errors(error, code):
    value = await primary.LibraryOfCongress(Fetcher(error)).search("x")
    assert value["errors"][0]["code"] == code and "private-network-details" not in str(value)


@pytest.mark.parametrize("change", [
    {"of": 0}, {"total": 99}, {"current": 2}, {"current": True}, {"perpage": 20},
    {"from": 2}, {"to": 2}, {"next": "https://evil.test/"}, {"previous": "https://evil.test/"},
])
async def test_inconsistent_pagination_is_partial_and_never_followed(change):
    fetcher = Fetcher(page(record(), **change))
    value = await primary.LibraryOfCongress(fetcher).search("x")
    assert value["status"] == "partial" and value["pagination_known"] is False
    assert value["has_more"] is None and len(fetcher.calls) == 1


async def test_excess_records_and_bad_records_cannot_claim_complete_page():
    fetcher = Fetcher(page(record(), record(id="https://www.loc.gov/item/2/"), perpage=1))
    value = await primary.LibraryOfCongress(fetcher).search("x", limit=1)
    assert value["status"] == "partial" and len(value["results"]) == 1
    assert value["returned_records"] == 2 and value["pagination_known"] is False
    fetcher = Fetcher(page(record(id="https://evil.test/1"), None, {"title": "missing ID"}))
    value = await primary.LibraryOfCongress(fetcher).search("x")
    assert value["status"] == "partial" and value["results"] == []
    assert "Skipped 3" in str(value["warnings"])


async def test_thumbnails_and_format_labels_never_synthesize_fulltext_urls():
    value = await primary.LibraryOfCongress(Fetcher(page(record(resources=[{
        "url": "https://www.loc.gov/resource/1/", "image": "https://tile.loc.gov/image.jpg",
        "files": [[{"url": "https://tile.loc.gov/thumb.jpg", "mimetype": "image/jpeg"}]],
    }])))).search("x")
    assert value["results"][0]["fulltext_urls"] == []


async def test_gate_has_documented_conservative_spacing_and_hour_cooldown(monkeypatch):
    ticks, sleeps = [0.0], []

    async def sleep(seconds):
        sleeps.append(seconds)
        ticks[0] += seconds

    gate = _RequestGate(3.1, cooldown=3600, clock=lambda: ticks[0], sleep=sleep)
    monkeypatch.setattr(primary, "_LOC_GATE", gate)
    fetcher = Fetcher(page())
    await primary.LibraryOfCongress(fetcher).search("first")
    await primary.LibraryOfCongress(fetcher).search("second")
    assert sleeps == [3.1]
    fetcher.payload, fetcher.status = {}, 429
    await primary.LibraryOfCongress(fetcher).search("third")
    assert gate.cooldown_remaining() == 3600
    ticks[0] += 3600
    fetcher.payload, fetcher.status = page(), 200
    assert (await primary.LibraryOfCongress(fetcher).search("fourth"))["status"] == "empty"


@pytest.mark.parametrize("alias,canonical", [
    (alias, canonical) for canonical, aliases in PRIMARY_LANGUAGE_VALUES.items() for alias in aliases
])
async def test_every_shared_language_alias_generates_loc_canonical_facet(alias, canonical):
    fetcher = Fetcher(page())
    result = await primary.LibraryOfCongress(fetcher).search("original query", language=alias)
    assert result["language"] == canonical and result["attempted"] is True
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["fa"] == ["language:" + canonical]


@pytest.mark.parametrize("alias,canonical,facet", [
    ("texts", "text", "book"), ("text", "text", "book"), ("book", "book", "book"),
    ("sound recording", "audio", "sound recording"), ("audio recording", "audio", "sound recording"),
    ("mixed material", "manuscript", "manuscript/mixed material"),
    ("photo/print/drawing", "photo", "photo, print, drawing"),
])
async def test_shared_material_canonical_names_keep_loc_domain_facets(alias, canonical, facet):
    fetcher = Fetcher(page())
    result = await primary.LibraryOfCongress(fetcher).search("x", material_type=alias)
    assert result["material_type"] == canonical
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["fa"] == ["original-format:" + facet]


@pytest.mark.parametrize("payload", [CrawlerNetworkError("private", status_code=403), b"forbidden"])
async def test_loc_403_starts_hour_cooldown_and_attempted_only_records_fetch(payload):
    first = await primary.LibraryOfCongress(Fetcher(payload, status=403)).search("x")
    other = Fetcher(page())
    second = await primary.LibraryOfCongress(other).search("x")
    assert first["errors"][0]["code"] == "blocked_by_source" and first["attempted"] is True
    assert 3590 <= first["errors"][0]["retry_after_seconds"] <= 3600
    assert second["errors"][0]["code"] == "cooling_down" and second["attempted"] is False
    assert other.calls == []


@pytest.mark.parametrize("kwargs,match", [
    ({"query": "x", "material_type": "video"}, "text, book, manuscript, newspaper, map, photo, audio"),
    ({"query": "x", "language": "unknown"}, "korean"),
    ({"query": "x", "limit": 50}, "1 to 20"),
    ({"query": "x", "year_from": 2001, "year_to": 2000}, "year_from"),
    ({"query": "x\u0085y"}, "printable"), ({"query": "x\u200by"}, "printable"),
])
def test_shared_validation_fails_before_provider_with_supported_values(kwargs, match):
    with pytest.raises(ValueError, match=match):
        validate_primary_search(**kwargs)


def test_shared_validation_normalizes_nfc_and_returns_reusable_provider_kwargs():
    query = unicodedata.normalize("NFD", "한국어")
    assert validate_primary_search(" " + query + " ", language="kor", material_type="texts") == {
        "query": "한국어", "limit": 10, "language": "korean", "material_type": "text",
        "year_from": None, "year_to": None}
