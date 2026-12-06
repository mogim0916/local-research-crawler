import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler import hal
from local_crawler.hal import HALProvider, ScholarlyHALProvider, normalize_hal_identifier
from local_crawler.scholarly import ScholarlySearch, normalize_identifier


class Gate:
    @asynccontextmanager
    async def turn(self):
        yield


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    monkeypatch.setattr(hal, "_HAL_GATE", Gate())


class Fetcher:
    def __init__(self, *records):
        self.records = records
        self.calls = []

    async def fetch(self, url, **options):
        self.calls.append((url, options))
        return SimpleNamespace(status_code=200, content=json.dumps({"response": {
            "numFound": len(self.records), "docs": list(self.records)}}).encode())


def record(**changes):
    return {"docid": 12345, "halId_s": "hal-00123456", "version_i": 2,
            "title_s": ["Synthetic study"], "uri_s": "https://hal.science/hal-00123456v2",
            "fileMain_s": "https://hal.science/hal-00123456/document", "submitType_s": "file", **changes}


@pytest.mark.parametrize("raw,expected", [
    ("hal:hal-00123456", "hal:hal-00123456"),
    ("https://hal.science/hal-00123456v2", "hal:hal-00123456v2"),
    ("https://shs.hal.science/halshs-00123456v1", "hal:halshs-00123456v1"),
])
def test_exact_identifier_normalization_retains_version(raw, expected):
    assert normalize_identifier(raw) == expected


@pytest.mark.parametrize("raw", ["hal:12345", "https://hal.science/hal-00123456/document",
                                     "https://hal.science/hal-00123456?token=x", "https://hal.science.evil/hal-00123456",
                                     "https://user:password@hal.science/hal-00123456", "hal:hal-00123456v0"])
def test_reject_unsafe_or_non_deposit_identifiers(raw):
    with pytest.raises(ValueError):
        normalize_identifier(raw)


@pytest.mark.asyncio
async def test_interactive_relevance_route_and_notice_results_leave_harvest_unchanged():
    fetcher = Fetcher(record(), record(docid=12346, halId_s="hal-00123457", uri_s=None,
                                      submitType_s="notice", fileMain_s=None))
    result = await ScholarlyHALProvider(fetcher).search("synthetic", limit=10)
    params = parse_qs(urlsplit(fetcher.calls[0][0]).query)
    assert params["sort"] == ["score desc"] and params["start"] == ["0"]
    assert "cursorMark" not in params and "fq" not in params
    assert len(result["results"]) == 2
    fulltext = result["results"][0]["fulltext_urls"][0]
    assert fulltext["url"] == "https://hal.science/hal-00123456v2/document"
    assert fulltext["provider_url"] == "https://hal.science/hal-00123456/document"
    assert fulltext["host_type"] == "repository" and fulltext["requires_robots"] is True
    assert fulltext["access"] == "unknown"
    assert result["results"][1]["fulltext_urls"] == []
    assert fetcher.calls[0][1] == {"respect_robots": False, "scope_prefix": hal.HAL_SEARCH}
    await HALProvider(fetcher).search("synthetic")
    params = parse_qs(urlsplit(fetcher.calls[1][0]).query)
    assert params["sort"] == ["docid asc"] and params["cursorMark"] == ["*"]
    assert "submitType_s:file" in params["fq"]


@pytest.mark.asyncio
async def test_resolve_exact_version_drops_mismatched_file():
    fetcher = Fetcher(record(fileMain_s="https://hal.science/hal-00123456v1/document"))
    result = await ScholarlyHALProvider(fetcher).resolve("hal:hal-00123456v2")
    assert result["results"][0]["identifiers"]["hal"] == "hal-00123456v2"
    assert result["results"][0]["fulltext_urls"] == []
    params = parse_qs(urlsplit(fetcher.calls[0][0]).query)
    assert params["q"] == ['halId_s:"hal-00123456"']
    assert params["fq"] == ["version_i:2"]
    wrong_version = await ScholarlyHALProvider(fetcher).resolve("hal:hal-00123456v3")
    assert wrong_version["results"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"version_i": 3}, {"uri_s": "https://hal.science/hal-00999999v2"}])
async def test_conflicting_hal_landing_or_version_is_not_accepted(changes):
    result = await ScholarlyHALProvider(Fetcher(record(**changes))).search("synthetic")
    assert result["results"] == []
    assert result["status"] == "partial"


@pytest.mark.asyncio
async def test_scholarly_explicit_hal_resolve_and_no_default_routing_change():
    fetcher = Fetcher(record())
    engine = ScholarlySearch(fetcher, SimpleNamespace())
    assert "hal" not in engine._routing(None, "auto")["selected_sources"]
    result = await engine.resolve("hal:hal-00123456v2", sources=["hal"])
    assert result["results"][0]["identifiers"]["hal"] == "hal-00123456v2"
    assert result["sources"][0]["status"] == "ok"
    await engine.aclose()


@pytest.mark.parametrize("discipline", [None, "", "unknown-field", 123])
def test_unknown_discipline_auto_preserves_requested_value_and_reason(discipline):
    engine = ScholarlySearch(None, SimpleNamespace(), providers={})
    expected = engine._routing(None, "auto", "clinical trial")
    actual = engine._routing(None, discipline, "clinical trial")
    assert actual["discipline"] == "auto"
    assert actual["requested_discipline"] == discipline
    assert actual["selected_sources"] == expected["selected_sources"]
    assert actual["discipline_note"]


def test_hal_identifier_helper_rejects_control_and_port():
    with pytest.raises(ValueError):
        normalize_hal_identifier("https://hal.science:8080/hal-00123456")
