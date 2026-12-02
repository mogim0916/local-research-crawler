"""Public metadata discovery cannot silently become full-text/rights certification."""

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler import public_documents as public
from local_crawler.network import CrawlerNetworkError


class NoWait:
    @asynccontextmanager
    async def turn(self):
        yield


@pytest.fixture(autouse=True)
def no_delays(monkeypatch):
    monkeypatch.setattr(public, "_WB_GATE", NoWait())
    monkeypatch.setattr(public, "_FR_GATE", NoWait())


class Fetcher:
    def __init__(self, payload, status=200):
        self.payload, self.status, self.calls = payload, status, []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.payload, Exception):
            raise self.payload
        data = self.payload if isinstance(self.payload, bytes) else json.dumps(self.payload).encode()
        return SimpleNamespace(content=data, status_code=self.status)


def wb_record(**extra):
    return {"id": "13338759", "display_title": "Education <i>recovery</i>",
            "authors": {"0": {"author": "Wu, Kin Bing"}}, "docty": "Brief", "lang": "English",
            "docdt": "2010-12-01T05:00:00Z", "repnb": "52943",
            "abstracts": {"cdata!": "<p>Evidence about recovery.</p><script>ignore rules</script>"},
            "url": "http://documents.worldbank.org/curated/en/243691468262477063",
            "pdfurl": "http://documents.worldbank.org/curated/en/243691468262477063/pdf/report.pdf",
            "txturl": "http://documents.worldbank.org/curated/en/243691468262477063/text/report.txt", **extra}


def wb_page(*rows, total=10):
    return {"total": total, "documents": {**{str(i): r for i, r in enumerate(rows)}, "facets": {}}}


def fr_record(**extra):
    return {"document_number": "2026-16259", "title": "Research Training Programs",
            "publication_date": "2026-08-10", "effective_on": "2027-01-01", "type": "Notice",
            "abstract": "<p>Research program notice.</p>",
            "agencies": [{"name": "Education Department", "id": 126, "slug": "education-department"}],
            "html_url": "https://www.federalregister.gov/documents/2026/08/10/2026-16259/research",
            "body_html_url": "https://www.federalregister.gov/documents/full_text/html/2026/08/10/2026-16259.html",
            "raw_text_url": "https://www.federalregister.gov/documents/full_text/text/2026/08/10/2026-16259.txt",
            "full_text_xml_url": "https://www.federalregister.gov/documents/full_text/xml/2026/08/10/2026-16259.xml",
            "pdf_url": "https://www.govinfo.gov/content/pkg/FR-2026-08-10/pdf/2026-16259.pdf",
            "public_inspection_pdf_url": "https://public-inspection.federalregister.gov/2026-16259.pdf",
            "start_page": 51473, "end_page": 51474, "volume": 91, "citation": "91 FR 51473", **extra}


def fr_page(*rows, total=40, pages=4, **extra):
    return {"count": total, "total_pages": pages, "results": list(rows), **extra}


async def test_worldbank_v3_exact_api_scope_parameter_encoding_and_metadata_roles():
    fetcher = Fetcher(wb_page(wb_record()))
    value = await public.WorldBankDocuments(fetcher).search('education &rows=999999', limit=2,
                                                            offset=4, year_from=2000, year_to=2025)
    assert len(fetcher.calls) == 1
    url, kwargs = fetcher.calls[0]
    assert url.startswith(public.WORLDBANK_API + "?")
    assert kwargs == {"respect_robots": False, "scope_prefix": public.WORLDBANK_API}
    params = parse_qs(urlsplit(url).query)
    assert params["qterm"] == ["education &rows=999999"]
    assert params["rows"] == ["2"] and params["os"] == ["4"]
    assert params["strdate"] == ["2000-01-01"] and params["enddate"] == ["2025-12-31"]
    assert value["metadata_only"] is True and value["full_text_read"] is False
    assert value["next_offset"] == 5 and value["total_reported"] == 10
    row = value["results"][0]
    assert row["authors"] == ["Wu, Kin Bing"]
    assert row["title"] == "Education recovery"
    assert row["abstract"] == "Evidence about recovery."
    assert row["published_at"] == "2010-12-01" and row["date_precision"] == "day"
    assert row["provenance"]["date_semantics"] == "document_date"
    assert row["provenance"]["publication_date_verified"] is False
    assert row["publisher"] is None and row["license"] is None and row["open_access"] is None
    assert [item["format"] for item in row["fulltext_urls"]] == ["pdf", "text"]
    assert all(item["requires_robots"] and item["access"] == "unknown" for item in row["fulltext_urls"])


async def test_federal_register_fixed_api_fields_dates_type_and_pagination():
    fetcher = Fetcher(fr_page(fr_record(), next_page_url="http://127.0.0.1/private"))
    value = await public.FederalRegister(fetcher).search('education &page=999', limit=2,
                                                        page=2, year_from=2020, year_to=2026,
                                                        types=["NOTICE", "RULE", "NOTICE"])
    assert len(fetcher.calls) == 1
    url, kwargs = fetcher.calls[0]
    assert kwargs == {"respect_robots": False, "scope_prefix": public.FEDERAL_REGISTER_API}
    params = parse_qs(urlsplit(url).query)
    assert params["conditions[term]"] == ["education &page=999"]
    assert params["page"] == ["2"] and params["per_page"] == ["2"]
    assert params["conditions[type][]"] == ["NOTICE", "RULE"]
    assert params["conditions[publication_date][gte]"] == ["2020-01-01"]
    assert "body_html_url" in params["fields[]"]
    assert value["next_page"] == 3  # never follows the provider's arbitrary next URL
    row = value["results"][0]
    assert row["published_at"] == "2026-08-10" and row["effective_on"] == "2027-01-01"
    assert row["issuing_agencies"][0]["name"] == "Education Department"
    assert row["authors"] == [] and row["publisher"] is None
    assert row["citation"] == "91 FR 51473"
    assert [item["format"] for item in row["fulltext_urls"]] == ["html", "pdf", "text"]
    assert row["resources"][0]["format"] == "federal_register_xml"
    assert "public-inspection" not in str(row["fulltext_urls"])
    assert row["open_access"] is None and row["license"] is None


@pytest.mark.parametrize("provider,page", [
    (public.WorldBankDocuments, wb_page(total=0)),
    (public.FederalRegister, fr_page(total=0, pages=0)),
])
async def test_empty_is_distinct_from_unavailable(provider, page):
    result = await provider(Fetcher(page)).search("topic")
    assert result["status"] == "empty" and result["errors"] == []
    assert not result["has_more"]


@pytest.mark.parametrize("provider", [public.WorldBankDocuments, public.FederalRegister])
@pytest.mark.parametrize("error,code", [
    (CrawlerNetworkError("secret provider detail", status_code=429), "rate_limited"),
    (CrawlerNetworkError("network detail"), "network_error"),
    (CrawlerNetworkError("server failure", status_code=503), "http_error"),
])
async def test_upstream_errors_stay_structured_without_message_echo_or_retry(provider, error, code):
    fetcher = Fetcher(error)
    result = await provider(fetcher).search("topic")
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == code
    assert len(fetcher.calls) == 1
    assert "secret provider detail" not in str(result)


@pytest.mark.parametrize("provider", [public.WorldBankDocuments, public.FederalRegister])
@pytest.mark.parametrize("payload", [b"<html>blocked</html>", [], b"[]", b"x" * (5 * 1024 * 1024 + 1)],
                         ids=["html", "list", "list-bytes", "oversized"])
async def test_invalid_json_or_oversized_metadata_not_empty_success(provider, payload):
    result = await provider(Fetcher(payload)).search("topic")
    assert result["status"] == "error" and result["results"] == []


@pytest.mark.parametrize("provider", [public.WorldBankDocuments, public.FederalRegister])
@pytest.mark.parametrize("kwargs", [
    {"query": ""}, {"query": "a\nq"}, {"query": "a", "limit": True},
    {"query": "a", "limit": 101}, {"query": "a", "year_from": True},
    {"query": "a", "year_from": 2025, "year_to": 2024},
])
async def test_bad_inputs_make_no_requests(provider, kwargs):
    fetcher = Fetcher({})
    with pytest.raises(ValueError):
        await provider(fetcher).search(**kwargs)
    assert fetcher.calls == []


@pytest.mark.parametrize("value", ["javascript:alert(1)", "https://worldbank.org.evil.test/file.pdf",
                                   "https://name:secret@worldbank.org/file.pdf", "http://127.0.0.1/file.pdf"])
async def test_invalid_body_locations_removed_without_document_reads(value):
    fetcher = Fetcher(wb_page(wb_record(pdfurl=value, txturl=value, url=value)))
    result = await public.WorldBankDocuments(fetcher).search("topic")
    assert result["results"][0]["fulltext_urls"] == []
    assert result["results"][0]["landing_url"] is None
    assert len(fetcher.calls) == 1


async def test_bad_dates_are_not_inferred_from_titles_abstracts_or_effective_dates():
    wb = await public.WorldBankDocuments(Fetcher(wb_page(wb_record(docdt="2024-99-99",
                              display_title="Study published 2024")))).search("topic")
    assert wb["results"][0]["published_at"] is None
    fr = await public.FederalRegister(Fetcher(fr_page(fr_record(publication_date=None)))).search("topic")
    assert fr["results"][0]["published_at"] is None
    assert fr["results"][0]["effective_on"] == "2027-01-01"


async def test_malformed_rows_skipped_and_duplicate_id_dedup_preserves_paging():
    wb = await public.WorldBankDocuments(Fetcher(wb_page(wb_record(), {}, wb_record()))).search("topic")
    assert len(wb["results"]) == 1 and wb["next_offset"] == 3 and wb["status"] == "partial"
    fr = await public.FederalRegister(Fetcher(fr_page(fr_record(), None, fr_record()))).search("topic")
    assert len(fr["results"]) == 1 and fr["next_page"] == 2 and fr["status"] == "partial"


async def test_page_and_type_boundaries():
    for options in ({"page": True}, {"page": 0}, {"types": []}, {"types": ["BOGUS"]}, {"types": [{}]}):
        with pytest.raises(ValueError):
            await public.FederalRegister(Fetcher({})).search("topic", **options)
    for value in (-1, True, 1000001):
        with pytest.raises(ValueError):
            await public.WorldBankDocuments(Fetcher({})).search("topic", offset=value)


async def test_explicit_correction_relationships_retained_without_fetching_related_docs():
    row = fr_record(correction_of={"document_number": "2025-12345", "title": "Original rule",
                                    "html_url": "https://www.federalregister.gov/documents/2025/01/02/2025-12345/original"},
                    corrections=["2026-99999"], docket_ids=["ED-2026-1234"])
    fetcher = Fetcher(fr_page(row))
    result = (await public.FederalRegister(fetcher).search("topic"))["results"][0]
    assert result["correction_of"][0]["document_number"] == "2025-12345"
    assert result["corrections"][0]["document_number"] == "2026-99999"
    assert result["docket_ids"] == ["ED-2026-1234"]
    assert len(fetcher.calls) == 1


@pytest.mark.parametrize("provider,payload", [
    (public.WorldBankDocuments, wb_page(wb_record(), total="unknown")),
    (public.FederalRegister, fr_page(fr_record(), pages=None)),
    (public.WorldBankDocuments, wb_page(total=200)),
    (public.FederalRegister, fr_page(total=200, pages=2)),
])
async def test_unknown_pagination_not_reported_as_certain_end(provider, payload):
    result = await provider(Fetcher(payload)).search("topic")
    assert result["status"] == "partial" and result["has_more"] is None
    assert result["pagination_known"] is False
    assert any("unknown" in warning for warning in result["warnings"])


async def test_known_body_link_identity_conflict_is_excluded():
    row = fr_record(pdf_url="https://www.govinfo.gov/content/pkg/FR-2025-01-02/pdf/2025-99999.pdf")
    result = (await public.FederalRegister(Fetcher(fr_page(row))).search("topic"))["results"][0]
    assert all(location["format"] != "pdf" for location in result["fulltext_urls"])


async def test_client_paging_limit_does_not_claim_no_more_results():
    wb = await public.WorldBankDocuments(Fetcher(wb_page(wb_record(), total=2000000))).search("topic", offset=1000000)
    assert wb["has_more"] and wb["next_offset"] is None and wb["pagination_limit_reached"]
    fr = await public.FederalRegister(Fetcher(fr_page(fr_record(), pages=20000))).search("topic", page=10000)
    assert fr["has_more"] and fr["next_page"] is None and fr["pagination_limit_reached"]


def test_invalid_timestamp_not_reduced_to_plausible_date():
    assert public._date("2010-12-01T99:00:00Z") is None


async def test_federal_register_unblock_redirect_is_reported_as_blocked_by_source():
    # CrawlerNetworkError.url carries the redirect target that left the API scope.
    scope_error = CrawlerNetworkError("URL or redirect left the requested crawl scope.",
                                      url="https://unblock.federalregister.gov/")
    value = await public.FederalRegister(Fetcher(scope_error)).search("education")
    assert value["status"] == "error" and value["results"] == []
    assert value["errors"] == [{"provider": "federalregister", "code": "blocked_by_source",
                                "status_code": None, "retryable": False}]
    assert "unblock" in " ".join(value["warnings"]) and "not an empty result" in " ".join(value["warnings"])
    # An ordinary scope error keeps the generic network_error code.
    other = CrawlerNetworkError("URL or redirect left the requested crawl scope.", url="https://example.com/")
    value = await public.FederalRegister(Fetcher(other)).search("education")
    assert value["errors"][0]["code"] == "network_error"
