from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers.kci import KciProvider
from local_crawler.scholarly import ScholarlySearch, _normalize_record

FIXTURES = Path(__file__).parent / "fixtures" / "scholarly_apis"
SECRET = "KCI-SECRET-key-98765"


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
        self.now = 10.0
        self.slept: list[float] = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def provider(fetcher, key=SECRET, clock=None):
    clock = clock or Clock()
    return KciProvider(fetcher, api_key=key, clock=clock, sleep=clock.sleep)


def params(fetcher, index=0):
    return {k: v[0] for k, v in parse_qs(urlsplit(fetcher.calls[index]["url"]).query).items()}


def http_error(code):
    return CrawlerNetworkError(f"HTTP {code} while fetching resource.",
                               url=f"https://open.kci.go.kr/po/openapi/openApiSearch.kci?key={SECRET}",
                               status_code=code)


async def test_without_a_key_nothing_is_requested_and_status_is_unconfigured():
    fetcher = FakeFetcher(load("kci_search.xml"))
    for call in (provider(fetcher, key="").search("독해 교육"), provider(fetcher, key="").resolve("doi:10.1234/x")):
        envelope = await call
        assert envelope["status"] == "unconfigured" and envelope["results"] == []
        assert "KCI_API_KEY" in envelope["error"] and "open.kci.go.kr" in envelope["error"]
        assert envelope["errors"][0]["code"] == "unconfigured" and envelope["auth_mode"] == "unconfigured"
    assert fetcher.calls == []


async def test_search_parses_korean_and_english_records():
    fetcher = FakeFetcher(load("kci_search.xml"))
    envelope = await provider(fetcher).search("독해 교육", limit=5)
    call = fetcher.calls[0]
    assert call["respect_robots"] is False
    assert call["scope"] == "https://open.kci.go.kr/po/openapi/openApiSearch.kci"
    assert params(fetcher) == {"key": SECRET, "apiCode": "articleSearch", "page": "1",
                               "displayCount": "10", "title": "독해 교육"}
    assert envelope["status"] == "ok" and envelope["total_matches"] == 2
    assert envelope["matched_field"] == "title" and len(fetcher.calls) == 1
    assert envelope["warnings"] == ["KCI omitted 1 malformed records."]
    korean, english = envelope["results"]
    assert korean["id"] == "kci:ART009000001"
    assert korean["title"] == "다문화 학급의 독해 교육 효과 분석"
    assert korean["title_english"] == "Analysis of reading instruction in multicultural classes"
    assert korean["authors"] == ["홍길동", "김철수"]  # affiliations are not part of the name
    assert korean["abstract"].startswith("본 연구는 다문화 학급에서") and "p < .05" in korean["abstract"]
    assert korean["venue"] == "한국독서교육학회지" and korean["publisher"] == "한국독서교육학회"
    assert korean["year"] == 2021 and korean["published_at"] == "2021-03"
    assert korean["doi"] == "10.12345/kjre.2021.12.1.101"
    assert korean["identifiers"] == {"kci": "ART009000001", "doi": "10.12345/kjre.2021.12.1.101"}
    assert korean["landing_url"] == ("https://www.kci.go.kr/kciportal/ci/sereArticleSearch/"
                                     "ciSereArtiView.kci?sereArticleSearchBean.artiId=ART009000001")
    assert korean["citation_count"] == 7 and korean["kci_original_open"] is True
    assert korean["work_type"] == "journal-article"
    # No full text is claimed from KCI's public-original flag.
    assert korean["fulltext_urls"] == [] and korean["open_access"] is None
    assert english["title"] == "Vocabulary growth in EFL readers" and "title_english" not in english
    assert english["abstract"].startswith("An English-only") and english["authors"] == ["Younghee Park"]
    assert english["doi"] is None and english["year"] == 2019 and english["published_at"] == "2019"
    assert english["kci_original_open"] is False
    assert SECRET not in json.dumps(envelope, ensure_ascii=False)
    assert all("key=" not in p["api_url"] for r in envelope["results"] for p in r["provenance"])


async def test_year_limits_and_display_count_use_documented_parameters():
    fetcher = FakeFetcher(load("kci_search.xml"))
    envelope = await provider(fetcher).search("독해", limit=30, year_from=2020, year_to=2022)
    got = params(fetcher)
    assert got["dateFrom"] == "202001" and got["dateTo"] == "202212" and got["displayCount"] == "50"
    assert [r["id"] for r in envelope["results"]] == ["kci:ART009000001"]  # 2019 record filtered out
    assert any("filter-mismatched" in w for w in envelope["warnings"])


@pytest.mark.parametrize("empty_fixture", ["kci_empty.xml", "kci_no_data.xml"])
async def test_title_miss_falls_back_to_keyword_once(empty_fixture):
    fetcher = FakeFetcher(load(empty_fixture), load("kci_search.xml"))
    envelope = await provider(fetcher).search("다문화")
    assert len(fetcher.calls) == 2
    assert [params(fetcher, i).get("title") for i in range(2)] == ["다문화", None]
    assert params(fetcher, 1)["keyword"] == "다문화"
    assert envelope["matched_field"] == "keyword" and len(envelope["results"]) == 2
    assert any("keyword field" in w for w in envelope["warnings"])
    fetcher = FakeFetcher(load(empty_fixture))
    envelope = await provider(fetcher).search("없는주제")
    assert envelope["status"] == "ok" and envelope["results"] == [] and len(fetcher.calls) == 2
    assert envelope["total_matches"] == 0 and envelope["matched_field"] == "keyword"
    assert envelope["warnings"] == [] and "errors" not in envelope


async def test_no_data_resolve_is_a_normal_empty_result_without_a_second_request():
    fetcher = FakeFetcher(load("kci_no_data.xml"))
    envelope = await provider(fetcher).resolve("doi:10.12345/missing")
    assert envelope["status"] == "ok" and envelope["results"] == []
    assert envelope["total_matches"] == 0 and len(fetcher.calls) == 1
    assert envelope["warnings"] == [] and "errors" not in envelope


async def test_explicit_zero_with_no_data_still_falls_back():
    body = load("kci_no_data.xml").replace(b"<resultMsg>", b"<total>0</total><resultMsg>")
    fetcher = FakeFetcher(body, load("kci_search.xml"))
    envelope = await provider(fetcher).search("다문화")
    assert envelope["status"] == "ok" and envelope["matched_field"] == "keyword"
    assert len(envelope["results"]) == 2 and len(fetcher.calls) == 2


@pytest.mark.parametrize("result_xml,expected", [
    ("<resultMsg>No Database</resultMsg>", "request_rejected"),
    ("<resultMsg>no data</resultMsg>", "request_rejected"),
    ("<resultMsg>Unknown error</resultMsg>", "request_rejected"),
    ("<total>0</total><resultMsg>Unknown error</resultMsg>", "request_rejected"),
    ("<resultMsg>No Data</resultMsg><resultMsg>Unknown error</resultMsg>", "request_rejected"),
    ("<total>3</total><resultMsg>No Data</resultMsg>", "request_rejected"),
    ("<total>invalid</total><resultMsg>No Data</resultMsg>", "request_rejected"),
    ("<resultMsg>No Data</resultMsg><resultMsg>등록되지 않은 key 입니다.</resultMsg>", "invalid_key"),
    ("<total>0</total><resultMsg>등록되지 않은 key 입니다.</resultMsg>", "invalid_key"),
])
async def test_other_messages_are_errors_and_do_not_trigger_keyword_fallback(result_xml, expected):
    body = f"<MetaData><outputData><result>{result_xml}</result></outputData></MetaData>".encode()
    fetcher = FakeFetcher(body)
    envelope = await provider(fetcher).search("없는주제")
    assert envelope["status"] == "error" and envelope["results"] == []
    assert envelope["errors"][0]["code"] == expected and len(fetcher.calls) == 1
    assert SECRET not in json.dumps(envelope, ensure_ascii=False)


@pytest.mark.parametrize("keyword_body,expected", [
    (load("kci_invalid_key.xml"), "invalid_key"),
    (b"<MetaData><outputData><result><resultMsg>Unknown error</resultMsg></result></outputData></MetaData>",
     "request_rejected"),
    (b"not xml", "invalid_response"),
])
async def test_keyword_failure_after_no_data_stays_an_error(keyword_body, expected):
    fetcher = FakeFetcher(load("kci_no_data.xml"), keyword_body)
    envelope = await provider(fetcher).search("없는주제")
    assert envelope["status"] == "error" and envelope["results"] == []
    assert envelope["errors"][0]["code"] == expected
    assert len(fetcher.calls) == 2 and params(fetcher, 1)["keyword"] == "없는주제"


async def test_open_access_only_returns_nothing_without_claiming_access():
    fetcher = FakeFetcher(load("kci_search.xml"))
    envelope = await provider(fetcher).search("독해", open_access_only=True)
    assert envelope["results"] == [] and fetcher.calls == []
    assert "open-access" in envelope["warnings"][0]


@pytest.mark.parametrize("kwargs", [
    {"query": ""}, {"query": "a\tb\x01"}, {"query": "ok", "limit": 0}, {"query": "ok", "limit": 51},
    {"query": "ok", "year_from": 2022, "year_to": 2020}, {"query": "ok", "year_from": 99}])
async def test_invalid_arguments_raise_before_any_request(kwargs):
    fetcher = FakeFetcher(b"")
    with pytest.raises(ValueError):
        await provider(fetcher).search(**kwargs)
    assert fetcher.calls == []


async def test_key_errors_from_the_api_are_a_sanitized_invalid_key():
    envelope = await provider(FakeFetcher(load("kci_invalid_key.xml"))).search("한국")
    assert envelope["status"] == "error" and envelope["results"] == []
    assert envelope["errors"][0]["code"] == "invalid_key" and "KCI_API_KEY" in envelope["error"]
    assert SECRET not in json.dumps(envelope, ensure_ascii=False)
    expired = load("kci_invalid_key.xml").replace("등록되지 않은 key 입니다.".encode(), "사용기간이 종료되었습니다".encode())
    assert (await provider(FakeFetcher(expired)).search("한국"))["errors"][0]["code"] == "invalid_key"
    other = load("kci_invalid_key.xml").replace("등록되지 않은 key 입니다.".encode(), "필수 요청 파라미터가 없음 => title".encode())
    envelope = await provider(FakeFetcher(other)).search("한국")
    assert envelope["errors"][0]["code"] == "request_rejected" and "title" not in json.dumps(envelope)


async def test_http_failures_never_expose_the_key_url_or_exception_text():
    clock = Clock()
    fetcher = FakeFetcher(http_error(429), load("kci_search.xml"))
    kci = provider(fetcher, clock=clock)
    envelope = await kci.search("독해")
    assert envelope["errors"][0]["code"] == "rate_limited" and len(fetcher.calls) == 1
    assert (await kci.search("독해"))["errors"][0]["code"] == "cooling_down" and len(fetcher.calls) == 1
    clock.now += 61
    assert (await kci.search("독해"))["status"] == "ok"
    cases = [(http_error(502), "upstream_unavailable"), (http_error(400), "request_rejected"),
             (CrawlerNetworkError(f"boom {SECRET}", url=SECRET), "network_error"),
             (RuntimeError(f"secret {SECRET}"), "network_error")]
    for exc, code in cases:
        envelope = await provider(FakeFetcher(exc)).search("독해")
        assert envelope["status"] == "error" and envelope["errors"][0]["code"] == code
        assert SECRET not in json.dumps(envelope, ensure_ascii=False), code


async def test_malformed_or_hostile_xml_is_an_error_not_an_empty_result():
    bomb = (b'<?xml version="1.0"?><!DOCTYPE MetaData [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'
            b"<MetaData><outputData><record>&b;</record></outputData></MetaData>")
    for body in (b"<html><body>blocked</body></html>", b"not xml", bomb,
                 "<Other/>".encode(), b"x" * (10 * 1024 * 1024 + 1)):
        fetcher = FakeFetcher(body)
        envelope = await provider(fetcher).search("독해")
        assert envelope["status"] == "error" and envelope["results"] == []
        assert envelope["errors"][0]["code"] in {"invalid_response", "invalid_or_oversized_response"}
        assert len(fetcher.calls) == 1


async def test_requests_are_spaced_one_second_apart():
    clock = Clock()
    kci = provider(FakeFetcher(load("kci_search.xml")), clock=clock)
    await kci.search("a")
    await kci.search("b")
    assert clock.slept[0] == pytest.approx(1.0)


async def test_resolve_by_article_id_and_doi():
    fetcher = FakeFetcher(load("kci_detail.xml"))
    envelope = await provider(fetcher).resolve("kci:art009000001")
    assert params(fetcher) == {"key": SECRET, "apiCode": "articleDetail", "id": "ART009000001"}
    record, = envelope["results"]
    assert record["authors"] == ["홍길동"] and record["keywords"] == ["독해", "다문화"]
    assert record["abstract"].startswith("상세 응답의 초록은") and record["doi"] == "10.12345/kjre.2021.12.1.101"
    assert record["provenance"][0]["resolved_identifier"] == "kci:ART009000001"
    fetcher = FakeFetcher(load("kci_search.xml"))
    envelope = await provider(fetcher).resolve("https://doi.org/10.12345/KJRE.2021.12.1.101")
    assert params(fetcher)["doi"] == "10.12345/kjre.2021.12.1.101"
    assert [r["id"] for r in envelope["results"]] == ["kci:ART009000001"]
    envelope = await provider(FakeFetcher(load("kci_search.xml"))).resolve("doi:10.99999/other")
    assert envelope["status"] == "ok" and envelope["results"] == []
    for bad in ("hello", "ART12", "https://example.org/x"):
        with pytest.raises(ValueError):
            await provider(FakeFetcher(b"")).resolve(bad)


def test_key_must_be_a_plain_ascii_token():
    for bad in ("with space", "키", "x" * 513):
        with pytest.raises(ValueError, match="ASCII token"):
            KciProvider(FakeFetcher(b""), api_key=bad)


async def test_envelope_feeds_scholarly_normalization():
    envelope = await provider(FakeFetcher(load("kci_search.xml"))).search("독해")
    korean, english = (_normalize_record(r, "kci") for r in envelope["results"])
    assert korean["title"] == "다문화 학급의 독해 교육 효과 분석"
    assert korean["authors"] == ["홍길동", "김철수"]
    assert korean["doi"] == "10.12345/kjre.2021.12.1.101"
    assert korean["identifiers"] == {"doi": "10.12345/kjre.2021.12.1.101"}
    assert korean["year"] == 2021 and korean["published_at"] == "2021-03"
    assert korean["sources"] == ["kci"] and korean["open_access"] is None
    assert korean["landing_url"].startswith("https://www.kci.go.kr/")
    assert korean["is_component"] is False and korean["work_type"] == "journal-article"
    assert english["identifiers"] == {} and english["year"] == 2019
    assert english["provenance"][0]["source_engine"] == "kci"


def kci_engine(fetcher, key=SECRET):
    return ScholarlySearch(fetcher, SimpleNamespace(kci_api_key=key),
                           providers={"kci": provider(fetcher, key=key)})


@pytest.mark.parametrize("identifier,fixture,canonical,code", [
    ("https://doi.org/10.12345/KJRE.2021.12.1.101", "kci_search.xml",
     "doi:10.12345/kjre.2021.12.1.101", "articleSearch"),
    ("kci:art009000001", "kci_detail.xml", "kci:ART009000001", "articleDetail"),
    ("ART009000001", "kci_detail.xml", "kci:ART009000001", "articleDetail"),
])
async def test_explicit_kci_metadata_resolution(identifier, fixture, canonical, code):
    fetcher = FakeFetcher(load(fixture))
    engine = kci_engine(fetcher)
    result = await engine.resolve(identifier, sources=["KCI"])
    partial = fixture == "kci_search.xml"  # includes a malformed row in addition to the DOI hit
    assert result["sources"][0]["status"] == ("partial" if partial else "ok")
    if partial:
        assert "malformed" in result["warnings"][0]
    assert params(fetcher)["apiCode"] == code
    row, = result["results"]
    assert row["matched_identifier"] == result["normalized_identifier"] == canonical
    assert row["provenance"][0]["resolved_identifier"] == canonical
    assert row["id"] == "kci:ART009000001"
    assert row["open_access"] is None and row["fulltext_urls"] == []
    assert SECRET not in json.dumps(result)
    again = await engine.resolve(canonical, sources=["kci"])
    assert again["sources"][0]["cache_state"] == ("miss" if partial else "hit")
    assert len(fetcher.calls) == (2 if partial else 1)


async def test_kci_resolution_requires_opt_in_and_exact_identifiers():
    fetcher = FakeFetcher(load("kci_detail.xml"))
    engine = kci_engine(fetcher)
    defaults = ["crossref", "openalex", "europepmc", "pubmed"]
    for doi, expected in [("10.12345/example", defaults),
                          ("10.48550/arXiv.1412.6980", ["arxiv", *defaults])]:
        result = await engine.resolve(doi)
        assert [s["source"] for s in result["sources"]] == expected
    for bad in ("kci:ART12", "ART1234567890123", "ART１２３４５６", "ART123456\n",
                "kci:10.1234/test", "doi:ART123456", "ART123456?foo"):
        with pytest.raises(ValueError):
            await engine.resolve(bad, sources=["kci"])
    with pytest.raises(ValueError):
        await engine.resolve("kci:ART009000001")
    other = await engine.resolve("pmid:12345", sources=["kci"])
    assert other["sources"][0]["status"] == "unsupported"
    assert fetcher.calls == []
    wrong = await engine.resolve("kci:ART009000002", sources=["kci", "crossref"])
    assert wrong["results"] == []
    assert [s["status"] for s in wrong["sources"]] == ["empty", "unsupported"]
    assert len(fetcher.calls) == 1


async def test_kci_resolution_reports_no_key_and_failure_without_leaking_credentials():
    fetcher = FakeFetcher(http_error(403))
    missing = await kci_engine(fetcher, key="").resolve("ART009000001", sources=["kci"])
    assert missing["sources"][0]["status"] == "unconfigured"
    assert not missing["sources"][0]["attempted"] and not fetcher.calls
    denied = await kci_engine(fetcher).resolve("10.12345/example", sources=["kci"])
    assert denied["sources"][0]["status"] == "error" and not denied["results"]
    assert len(fetcher.calls) == 1 and SECRET not in json.dumps(denied)


async def test_explicit_kci_resolve_tool_returns_metadata_only(tmp_path):
    from fastmcp import Client

    from local_crawler.config import Settings
    from local_crawler.server import build_mcp
    from local_crawler.service import CrawlerService

    fetcher = FakeFetcher(load("kci_detail.xml"))
    service = CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox"))
    service.scholarly.providers["kci"] = provider(fetcher)
    try:
        async with Client(build_mcp(service)) as client:
            tool = next(t for t in await client.list_tools() if t.name == "resolve_paper")
            assert "kci:ART" in tool.description and "metadata only" in tool.description
            result = await client.call_tool("resolve_paper", {"identifier": "ART009000001", "sources": ["kci"]})
            data = json.loads(result.content[0].text)
            assert data["results"][0]["matched_identifier"] == "kci:ART009000001"
            assert "document" not in data and not data["results"][0]["fulltext_urls"]
            assert len(fetcher.calls) == 1
    finally:
        await service.aclose()
