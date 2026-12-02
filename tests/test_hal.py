import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler import hal
from local_crawler.hal import HALProvider, HALProviderError
from local_crawler.network import CrawlerNetworkError


class NoWait:
    @asynccontextmanager
    async def turn(self):
        yield


@pytest.fixture(autouse=True)
def no_request_delay(monkeypatch):
    monkeypatch.setattr(hal, "_HAL_GATE", NoWait())


class FakeFetcher:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.payload, Exception):
            raise self.payload
        content = self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()
        return SimpleNamespace(content=content, status_code=self.status)


def record(**overrides):
    return {"docid": "1002366", "halId_s": "halshs-00985463",
            "title_s": ["L'expression de l'opinion"], "authFullName_s": ["Alexis Ferrand"],
            "uri_s": "https://shs.hal.science/halshs-00985463v2",
            "fileMain_s": "https://shs.hal.science/halshs-00985463/document",
            "submitType_s": "file", "docType_s": "COMM", "openAccess_bool": True,
            "publicationDate_s": "2014-05-23", "publicationDateY_i": 2014,
            "language_s": ["fr"], "domain_s": ["0.shs", "1.shs.socio"],
            "licence_s": "https://about.hal.science/hal-authorisation-v1/", **overrides}


def page(*records, cursor="next+/="):
    return {"response": {"numFound": 9448, "docs": list(records)}, "nextCursorMark": cursor}


@pytest.mark.asyncio
async def test_fixed_metadata_scope_query_boundaries_and_no_body_download():
    fetcher = FakeFetcher(page(record()))
    result = await HALProvider(fetcher).search('text:(économie OR sociologie) &rows=9999', limit=3,
                                               year_from=2010, year_to=2020, cursor_mark="opaque+/=")
    assert len(fetcher.calls) == 1
    url, kwargs = fetcher.calls[0]
    assert url.startswith(hal.HAL_SEARCH + "?")
    assert kwargs == {"respect_robots": False, "scope_prefix": hal.HAL_SEARCH}
    params = parse_qs(urlsplit(url).query)
    assert params["rows"] == ["3"]
    assert params["q"] == ['text:(économie OR sociologie) &rows=9999']
    assert params["cursorMark"] == ["opaque+/="]
    assert params["sort"] == ["docid asc"]
    assert params["fq"] == ["submitType_s:file", "fileMain_s:[* TO *]", "publicationDateY_i:[2010 TO 2020]"]
    assert result["has_more"] is True and result["next_cursor_mark"] == "next+/="
    item = result["results"][0]
    assert item["year"] == 2014 and item["published_at"] == "2014-05-23"
    assert item["provenance"]["date_semantics"] == "hal_calculated_search_date"
    assert item["provenance"]["publication_date_verified"] is False
    assert item["authors"] == ["Alexis Ferrand"]
    assert item["publisher"] is None and item["publishers"] == []
    assert item["open_access"] is None
    assert item["provenance"]["openAccess_bool"] is True
    assert item["provenance"]["metadata_license"] == "CC0"
    assert item["fulltext_urls"][0] == {"url": record()["fileMain_s"], "format": "unknown",
                                          "source": "hal", "access": "unknown", "requires_robots": True,
                                          "license": record()["licence_s"]}


@pytest.mark.asyncio
async def test_publishers_remain_observed_not_replaced_with_repository_or_journal():
    fetcher = FakeFetcher(page(record(publisher_s=["Press A", "Press B"], journalPublisher_s="Journal Press",
                                     producedDate_s="2010-01-05", publicationDate_s="2014-05")))
    item = (await HALProvider(fetcher).search("sociologie"))["results"][0]
    assert item["publishers"] == ["Press A", "Press B"]
    assert item["publisher"] == "Press A; Press B" and item["journal_publisher"] == "Journal Press"
    assert item["published_at"] == "2014-05"


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"fileMain_s": "http://shs.hal.science/halshs-00985463/document"},
    {"fileMain_s": "https://shs.hal.science.evil.example/halshs-00985463/document"},
    {"fileMain_s": "https://user:secret@hal.science/halshs-00985463/document"},
    {"fileMain_s": "https://hal.science/hal-00123456/document"},
    {"fileMain_s": "https://hal.science/halshs-00985463/document?token=secret"},
    {"fileMain_s": "https://127.0.0.1/halshs-00985463/document"},
    {"fileMain_s": None}, {"submitType_s": "notice"}, {"halId_s": "../../private"},
])
async def test_ineligible_file_candidates_are_not_advertised(overrides):
    fetcher = FakeFetcher(page(record(**overrides)))
    result = await HALProvider(fetcher).search("sociologie")
    assert result["results"] == [] and result["has_more"] is True
    assert len(result["warnings"]) == 2
    assert len(fetcher.calls) == 1


@pytest.mark.asyncio
async def test_metadata_only_notices_are_explicit_and_no_guessed_file():
    fetcher = FakeFetcher(page(record(submitType_s="notice", fileMain_s=None, openAccess_bool=True)))
    result = await HALProvider(fetcher).search("sociologie", files_only=False)
    assert result["results"][0]["fulltext_urls"] == []
    assert result["results"][0]["open_access"] is None
    assert "fq" not in parse_qs(urlsplit(fetcher.calls[0][0]).query)


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor,records,more", [("*", [record()], False), (None, [record()], False),
                                               ("new", [], False), ("new", [record()], True)])
async def test_cursor_stopping_does_not_depend_on_page_being_full(cursor, records, more):
    result = await HALProvider(FakeFetcher(page(*records, cursor=cursor))).search("sociologie", limit=100)
    assert result["has_more"] is more


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,status,code", [
    (b"<html>Failure echo secret</html>", 200, "invalid_response"),
    ({"response": {"docs": "wrong"}}, 200, "invalid_response"),
    (page(record(), cursor="new\nline"), 200, "invalid_response"),
    ({"secret": "query"}, 429, "rate_limited"),
    ({"secret": "query"}, 503, "upstream_unavailable"),
    (CrawlerNetworkError("echo secret", status_code=429), 200, "rate_limited"),
    (CrawlerNetworkError("echo secret", status_code=403), 200, "upstream_error"),
])
async def test_structured_failure_without_reflected_content(payload, status, code):
    with pytest.raises(HALProviderError) as caught:
        await HALProvider(FakeFetcher(payload, status)).search("private query")
    assert caught.value.code == code
    assert "secret" not in str(caught.value) and "private query" not in str(caught.value)
    assert caught.value.as_dict()["provider"] == "hal"
    if code == "upstream_error":
        assert caught.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [{"limit": 101}, {"limit": True}, {"query": ""},
                                      {"year_from": True}, {"year_from": 2024, "year_to": 2023},
                                      {"cursor_mark": ""}, {"files_only": "true"}])
async def test_bad_parameters_fail_before_network(kwargs):
    fetcher = FakeFetcher(page(record()))
    with pytest.raises(ValueError):
        await HALProvider(fetcher).search(**{"query": "test", **kwargs})
    assert fetcher.calls == []


@pytest.mark.asyncio
async def test_metadata_limit_is_checked_before_json_parse(monkeypatch):
    monkeypatch.setattr(hal, "_MAX_METADATA_BYTES", 20)
    with pytest.raises(HALProviderError, match="response_too_large"):
        await HALProvider(FakeFetcher(b"x" * 21)).search("test")
