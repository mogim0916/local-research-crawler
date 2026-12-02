import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from local_crawler import filings
from local_crawler.filings import SEC_SUBMISSIONS_BASE, SEC_TICKERS_URL, SecFilings
from local_crawler.network import CrawlerNetworkError


CONTACT = "test-operator@research.example"
CIK = "0000320193"


class NoWait:
    @asynccontextmanager
    async def turn(self):
        yield


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(filings, "_SEC_GATE", NoWait())


class FakeFetcher:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def fetch_sec_api(self, url, *, contact_email=""):
        self.calls.append(url)
        assert contact_email == CONTACT
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return SimpleNamespace(content=response if isinstance(response, bytes) else json.dumps(response).encode())


def columns(*records):
    fields = ("accessionNumber", "filingDate", "reportDate", "form", "primaryDocument", "isInlineXBRL")
    return {key: [record.get(key, "") for record in records] for key in fields}


def row(accession="0001193125-25-000001", form="10-K", filed="2025-02-01", **extra):
    return {"accessionNumber": accession, "filingDate": filed, "reportDate": "2024-12-31",
            "form": form, "primaryDocument": "annual.htm", "isInlineXBRL": 1, **extra}


def payload(records=None, files=None):
    return {"cik": int(CIK), "name": "Example Devices Inc.", "tickers": ["EXDV"],
            "filings": {"recent": columns(*(records if records is not None else [row()])), "files": files or []}}


def fetcher_for(data, **extra):
    return FakeFetcher({f"{SEC_SUBMISSIONS_BASE}CIK{CIK}.json": data, **extra})


@pytest.mark.asyncio
async def test_company_cik_metadata_has_issuer_path_and_distinct_date_fields():
    fetcher = fetcher_for(payload())
    result = await SecFilings(fetcher, CONTACT).search("CIK:320193", forms=["10-k"], year_from=2025, year_to=2025)
    item = result["results"][0]
    assert result["status"] == "ok"
    assert item["cik"] == CIK
    assert item["filing_date"] == "2025-02-01" and item["report_date"] == "2024-12-31"
    assert item["primary_document_url"] == "https://www.sec.gov/Archives/edgar/data/320193/000119312525000001/annual.htm"
    assert "1193125/" not in item["primary_document_url"]
    assert item["is_inline_xbrl"] is True
    assert item["content_scope"] == "filing_metadata_only" and not item["full_text_fetched"]
    assert len(fetcher.calls) == 1


@pytest.mark.asyncio
async def test_missing_contact_is_explicit_and_uses_no_network():
    fetcher = FakeFetcher({})
    result = await SecFilings(fetcher).search("EXDV")
    assert result["status"] == "configuration_required"
    assert result["configuration_key"] == "SEC_CONTACT_EMAIL"
    assert not fetcher.calls


@pytest.mark.asyncio
async def test_company_ticker_and_duplicate_share_classes_collapse_by_cik():
    companies = {"0": {"cik_str": 320193, "ticker": "EXDV", "title": "Example Devices Inc."},
                 "1": {"cik_str": 320193, "ticker": "EXDV.A", "title": "Example Devices Inc."},
                 "2": {"cik_str": 456, "ticker": "OTHER", "title": "Example Ventures Ltd."}}
    fetcher = fetcher_for(payload(), **{SEC_TICKERS_URL: companies})
    provider = SecFilings(fetcher, CONTACT)
    first = await provider.search("exdv")
    second = await provider.search("Example Devices Inc.")
    assert first["company"]["cik"] == second["company"]["cik"] == CIK
    assert fetcher.calls.count(SEC_TICKERS_URL) == 1
    assert len(second["company_candidates"]) == 1
    assert second["company_candidates"][0]["tickers"] == ["EXDV", "EXDV.A"]


@pytest.mark.asyncio
async def test_ambiguous_name_returns_candidates_without_fetching_wrong_company():
    companies = {"0": {"cik_str": 123, "ticker": "FIRST", "title": "Example First"},
                 "1": {"cik_str": 456, "ticker": "SECOND", "title": "Example Second"}}
    fetcher = FakeFetcher({SEC_TICKERS_URL: companies})
    result = await SecFilings(fetcher, CONTACT).search("Example")
    assert result["status"] == "company_ambiguous" and len(result["company_candidates"]) == 2
    assert result["results"] == [] and fetcher.calls == [SEC_TICKERS_URL]


@pytest.mark.asyncio
async def test_topic_search_is_not_misreported_as_fulltext_search():
    fetcher = FakeFetcher({SEC_TICKERS_URL: {}})
    result = await SecFilings(fetcher, CONTACT).search("artificial intelligence risk")
    assert result["status"] == "company_not_found"
    assert result["search_scope"] == "company_filing_metadata"
    assert result["full_text_fetched"] is False


@pytest.mark.asyncio
async def test_form_amendments_are_exact_and_remain_distinct_accessions():
    data = payload([row(), row("0001193125-25-000002", "10-K/A")])
    provider = SecFilings(fetcher_for(data), CONTACT)
    original = await provider.search(CIK, forms=["10-K"])
    both = await provider.search(CIK, forms=["10-K", "10-K/A"])
    assert len(original["results"]) == 1 and original["results"][0]["form"] == "10-K"
    assert len(both["results"]) == 2


@pytest.mark.asyncio
async def test_historical_date_window_and_accession_deduplication():
    name = f"CIK{CIK}-submissions-001.json"
    excluded = f"CIK{CIK}-submissions-002.json"
    data = payload([row()], files=[
        {"name": name, "filingFrom": "2023-01-01", "filingTo": "2025-02-01"},
        {"name": excluded, "filingFrom": "2010-01-01", "filingTo": "2011-01-01"},
    ])
    fetcher = fetcher_for(data, **{SEC_SUBMISSIONS_BASE + name: columns(
        row(), row("0001193125-24-000001", filed="2024-03-01"),
    )})
    result = await SecFilings(fetcher, CONTACT).search(CIK, year_from=2024)
    assert len(result["results"]) == 2
    assert result["coverage"]["older_files_checked"] == [name]
    assert result["coverage"]["requested_period_exhausted"] is True
    assert SEC_SUBMISSIONS_BASE + excluded not in fetcher.calls


@pytest.mark.asyncio
async def test_historical_file_bound_and_unsafe_filenames_are_reported():
    names = [f"CIK{CIK}-submissions-{index:03d}.json" for index in range(1, 6)]
    files = [{"name": name} for name in names] + [{"name": "../private.json"}]
    fetcher = fetcher_for(payload([], files), **{SEC_SUBMISSIONS_BASE + name: columns() for name in names})
    result = await SecFilings(fetcher, CONTACT).search(CIK)
    assert len(result["coverage"]["older_files_checked"]) == 3
    assert len(fetcher.calls) == 4 and result["status"] == "partial"
    assert not result["coverage"]["requested_period_exhausted"]


@pytest.mark.asyncio
async def test_historical_access_failure_keeps_current_results_and_partial_coverage():
    name = f"CIK{CIK}-submissions-001.json"
    fetcher = fetcher_for(payload(files=[{"name": name}]), **{
        SEC_SUBMISSIONS_BASE + name: CrawlerNetworkError("blocked", status_code=403),
    })
    result = await SecFilings(fetcher, CONTACT).search(CIK)
    assert len(result["results"]) == 1 and result["status"] == "partial"
    assert any("unavailable" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_missing_history_list_is_unknown_coverage_not_explicitly_empty_history():
    data = payload()
    del data["filings"]["files"]
    result = await SecFilings(fetcher_for(data), CONTACT).search(CIK)
    assert len(result["results"]) == 1
    assert result["status"] == "partial"
    assert result["coverage"]["history_descriptors_available"] is False
    assert result["coverage"]["requested_period_exhausted"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("document", ["https://evil.example/a.htm", "../private.htm", "%252e%252e/private.htm", "", None])
async def test_missing_or_unsafe_document_provides_index_only(document):
    result = await SecFilings(fetcher_for(payload([row(primaryDocument=document)])), CONTACT).search(CIK)
    item = result["results"][0]
    assert item["primary_document_url"] is None and item["filing_index_url"].startswith("https://www.sec.gov/")
    assert item["warnings"]


@pytest.mark.asyncio
async def test_xml_stylesheet_relative_subpath_is_allowed():
    result = await SecFilings(fetcher_for(payload([row(primaryDocument="xslF345X05/form4.xml")])), CONTACT).search(CIK)
    assert result["results"][0]["primary_document_url"].endswith("/xslF345X05/form4.xml")


@pytest.mark.asyncio
async def test_inconsistent_arrays_skip_rows_and_do_not_claim_exhaustive():
    data = payload([row(), row("0001193125-25-000002")])
    data["filings"]["recent"]["filingDate"] = ["2025-02-01"]
    result = await SecFilings(fetcher_for(data), CONTACT).search(CIK)
    assert len(result["results"]) == 1 and result["status"] == "partial"
    assert not result["coverage"]["requested_period_exhausted"]


@pytest.mark.asyncio
async def test_wrong_issuer_and_challenge_html_do_not_become_successful_empty_results():
    wrong = payload()
    wrong["cik"] = 123
    for data in (wrong, b"<html>Access denied</html>"):
        result = await SecFilings(fetcher_for(data), CONTACT).search(CIK)
        assert result["status"] == "invalid_response" and result["results"] == []


@pytest.mark.asyncio
async def test_upstream_status_is_reported_without_retry_or_contact_disclosure():
    fetcher = fetcher_for(CrawlerNetworkError("upstream blocked " + CONTACT, status_code=403))
    result = await SecFilings(fetcher, CONTACT).search(CIK)
    assert result["status"] == "access_error" and result["upstream_status_code"] == 403
    assert CONTACT not in json.dumps(result) and len(fetcher.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"company": ""}, {"company": "A\nB"}, {"company": "A", "limit": True},
    {"company": "A", "forms": "10-K"}, {"company": "A", "forms": []},
    {"company": "A", "year_from": 2025, "year_to": 2024},
    {"company": "A", "year_from": True},
])
async def test_invalid_input_uses_no_network(kwargs):
    fetcher = FakeFetcher({})
    with pytest.raises(ValueError):
        await SecFilings(fetcher, CONTACT).search(**kwargs)
    assert not fetcher.calls
