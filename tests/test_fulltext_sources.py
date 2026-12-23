"""Official open-access full-text routes: Springer Nature, CORE, OSF preprints (offline)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from local_crawler import fulltext_sources as fts
from local_crawler.config import Settings
from local_crawler.network import CrawlerNetworkError, FetchResult

FIX = Path(__file__).parent / "fixtures" / "fulltext_sources"
SPRINGER_KEY = "sn-secret-KEY-1234567890"
CORE_KEY = "core-secret-KEY-abcdef"
SETTINGS = Settings(springer_nature_api_key=SPRINGER_KEY, core_api_key=CORE_KEY)
KEYLESS = Settings()

FILE_ID = "0123456789abcdef01234567"
LICENSE_ID = "563c1cf88c5e4a3877f9e96a"
WATERBUTLER = f"https://files.osf.io/v1/resources/abc12_v1/providers/osfstorage/{FILE_ID}"


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(fts, "_sleep", no_sleep)
    fts._reset_state_for_tests()
    yield
    fts._reset_state_for_tests()


def read(name: str) -> bytes:
    return (FIX / name).read_bytes()


class FakeFetcher:
    """Maps URL prefixes to responses; records every request with its flags."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls: list[dict] = []

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None):
        self.calls.append({"url": url, "respect_robots": respect_robots, "scope_prefix": scope_prefix})
        for prefix, reply in self.routes.items():
            if url.startswith(prefix):
                if isinstance(reply, int):
                    raise CrawlerNetworkError("HTTP failure for " + url, url=url, status_code=reply)
                if isinstance(reply, BaseException):
                    raise reply
                content = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
                return FetchResult(url, content, "application/json", 200)
        raise CrawlerNetworkError("no route " + url, url=url, status_code=404)


def osf_routes(*, file_name="osf_file_pdf.json", preprint="osf_preprint.json"):
    return {
        "https://api.osf.io/v2/preprints/": read(preprint),
        f"https://api.osf.io/v2/files/{FILE_ID}/": read(file_name),
        f"https://api.osf.io/v2/licenses/{LICENSE_ID}/": read("osf_license.json"),
    }


FMT = "?format=jsonapi"


def paper(doi=None, **extra):
    record = {"identifiers": {"doi": doi} if doi else {}, "title": "t", "open_access": None}
    record.update(extra)
    return record


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- scopes / status

def test_scope_allowlist_is_exact():
    assert fts.OFFICIAL_API_SCOPES == {
        "springer_nature_openaccess_jats": "https://api.springernature.com/openaccess/jats",
        "osf_waterbutler_download": "https://files.osf.io/v1/resources/",
    }
    assert all(v.startswith("https://") for v in fts.OFFICIAL_API_SCOPES.values())


def test_source_status_lists_configured_and_unconfigured_without_keys():
    rows = {r["source"]: r for r in fts.fulltext_source_status(KEYLESS)}
    assert rows["springer_nature_open_access"]["configured"] is False
    assert "SPRINGER_NATURE_API_KEY" in rows["springer_nature_open_access"]["hint"]
    assert rows["core"]["status"] == "unconfigured"
    assert rows["osf_preprints"]["configured"] is True and rows["osf_preprints"]["needs_key"] is False
    configured = fts.fulltext_source_status(SETTINGS)
    assert {r["source"]: r["status"] for r in configured}["core"] == "configured"
    blob = json.dumps(configured)
    assert SPRINGER_KEY not in blob and CORE_KEY not in blob


def test_settings_read_keys_from_env_and_hide_them_in_repr(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SPRINGER_NATURE_API_KEY", " abc ")
    monkeypatch.setenv("CORE_API_KEY", "def")
    settings = Settings.from_env()
    assert (settings.springer_nature_api_key, settings.core_api_key) == ("abc", "def")
    assert "abc" not in repr(settings) and "def" not in repr(settings)


# --------------------------------------------------------------------------- Springer Nature

def test_springer_open_access_doi_returns_keyless_jats_candidate_and_one_api_hit():
    fetcher = FakeFetcher({"https://api.springernature.com/": read("springer_oa_jats_hit.xml")})
    doi = "10.1186/S12345-020-00001-X"  # upper case must map to the stored lower-case DOI
    found = run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper(doi)))
    springer = [c for c in found if c["provider"] == "springer_nature_open_access"]
    assert len(springer) == 1
    cand = springer[0]
    assert cand["format"] == "jats_xml" and cand["api_scope"] == fts.OFFICIAL_API_SCOPES[
        "springer_nature_openaccess_jats"]
    assert cand["url"] == "https://api.springernature.com/openaccess/jats?q=doi:10.1186/s12345-020-00001-x"
    assert cand["license"] == "https://creativecommons.org/licenses/by/4.0/"
    assert cand["requires_key"] is True
    assert SPRINGER_KEY not in json.dumps(found)
    sent = [c for c in fetcher.calls if "springernature" in c["url"]]
    assert len(sent) == 1 and sent[0]["respect_robots"] is False
    assert sent[0]["scope_prefix"] == cand["api_scope"]
    assert f"api_key={SPRINGER_KEY}" in sent[0]["url"]  # key only in the documented parameter

    # Fetching the candidate reuses the lookup response: no second API hit, key still absent from URL.
    result = run(fts.fetch_official_candidate(fetcher, SETTINGS, cand))
    assert result.status_code == 200 and b"Synthetic body text" in result.content
    assert result.url == cand["url"] and SPRINGER_KEY not in result.url
    assert len([c for c in fetcher.calls if "springernature" in c["url"]]) == 1


def test_springer_closed_or_unmatched_doi_yields_no_candidate_with_reason():
    fetcher = FakeFetcher({"https://api.springernature.com/": read("springer_oa_jats_empty.xml")})
    lookup = run(fts.official_fulltext_lookup(fetcher, SETTINGS, paper("10.1007/s00000-000-0000-0")))
    assert lookup["candidates"] == []
    assert {"source": "springer_nature_open_access", "status": "no_open_access_record"}.items() <= next(
        r for r in lookup["sources"] if r["source"] == "springer_nature_open_access").items()
    # A hit for a different DOI must not be accepted either.
    other = FakeFetcher({"https://api.springernature.com/": read("springer_oa_jats_hit.xml")})
    assert run(fts.official_fulltext_candidates(other, SETTINGS, paper("10.1007/s99999-999-9999-9"))) == []


def test_springer_skipped_when_metadata_says_closed_and_for_foreign_prefix():
    fetcher = FakeFetcher({})
    lookup = run(fts.official_fulltext_lookup(fetcher, SETTINGS, paper("10.1007/s1-2", open_access=False)))
    assert lookup["candidates"] == []
    assert all("springernature" not in c["url"] for c in fetcher.calls)
    assert {"source": "springer_nature_open_access", "status": "skipped"}.items() <= lookup["sources"][0].items()
    fetcher = FakeFetcher({})
    run(fts.official_fulltext_candidates(fetcher, KEYLESS, paper("10.1016/j.example.2020.1")))
    assert all("springernature" not in c["url"] for c in fetcher.calls)


def test_springer_keyless_makes_no_request_and_reports_unconfigured():
    fetcher = FakeFetcher({})
    lookup = run(fts.official_fulltext_lookup(fetcher, KEYLESS, paper("10.1186/s12345-020-00001-x")))
    assert lookup["candidates"] == []
    row = next(r for r in lookup["sources"] if r["source"] == "springer_nature_open_access")
    assert row["status"] == "unconfigured" and "SPRINGER_NATURE_API_KEY" in row["reason"]
    assert fetcher.calls == []


@pytest.mark.parametrize("status,code", [(401, "invalid_key"), (403, "forbidden"), (429, "rate_limited"),
                                         (503, "upstream_unavailable"), (None, "network_error")])
def test_springer_errors_are_sanitized(status, code):
    exc = CrawlerNetworkError(f"failed {SPRINGER_KEY}", url=f"https://x/?api_key={SPRINGER_KEY}",
                              status_code=status)
    fetcher = FakeFetcher({"https://api.springernature.com/": exc})
    lookup = run(fts.official_fulltext_lookup(fetcher, SETTINGS, paper("10.1186/s12345-020-00001-x")))
    assert lookup["candidates"] == []
    row = next(r for r in lookup["sources"] if r["source"] == "springer_nature_open_access")
    assert row["status"] == code
    assert SPRINGER_KEY not in json.dumps(lookup) and "api_key" not in json.dumps(lookup)


def test_springer_rate_limit_starts_cooldown_without_further_requests():
    fetcher = FakeFetcher({"https://api.springernature.com/": 429})
    pap = paper("10.1186/s12345-020-00001-x")
    run(fts.official_fulltext_lookup(fetcher, SETTINGS, pap))
    again = run(fts.official_fulltext_lookup(fetcher, SETTINGS, pap))
    assert len([c for c in fetcher.calls if "springernature" in c["url"]]) == 1
    assert next(r for r in again["sources"] if r["source"] == "springer_nature_open_access")["status"] == "cooling_down"


def test_springer_candidate_cannot_be_redirected_to_other_urls_or_scopes():
    fetcher = FakeFetcher({})
    for bad in (
        {"url": "https://api.springernature.com/openaccess/json?q=doi:10.1007/x-y", "provider": "springer_nature_open_access",
         "api_scope": fts.OFFICIAL_API_SCOPES["springer_nature_openaccess_jats"], "requires_key": True},
        {"url": "https://evil.example/openaccess/jats?q=doi:10.1007/x-y", "provider": "springer_nature_open_access",
         "api_scope": fts.OFFICIAL_API_SCOPES["springer_nature_openaccess_jats"], "requires_key": True},
        {"url": "https://example.org/a.pdf", "api_scope": "https://example.org/", "provider": "x"},
    ):
        with pytest.raises(fts.OfficialSourceError) as err:
            run(fts.fetch_official_candidate(fetcher, SETTINGS, bad))
        assert err.value.code == "candidate_not_allowed"
    assert fetcher.calls == []


def test_springer_key_never_leaks_through_fetch_failure():
    cand = {"url": "https://api.springernature.com/openaccess/jats?q=doi:10.1186/s1-2", "format": "jats_xml",
            "provider": "springer_nature_open_access", "api_scope": fts.OFFICIAL_API_SCOPES[
                "springer_nature_openaccess_jats"], "requires_key": True}
    fetcher = FakeFetcher({"https://api.springernature.com/": CrawlerNetworkError(
        f"x {SPRINGER_KEY}", url=f"u?api_key={SPRINGER_KEY}", status_code=401)})
    with pytest.raises(fts.OfficialSourceError) as err:
        run(fts.fetch_official_candidate(fetcher, SETTINGS, cand))
    assert err.value.code == "invalid_key" and SPRINGER_KEY not in str(err.value) and err.value.__cause__ is None
    assert err.value.__suppress_context__


def test_springer_xml_entities_and_garbage_are_not_accepted():
    bomb = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "x">]><response><records/></response>'
    fetcher = FakeFetcher({"https://api.springernature.com/": bomb})
    assert run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.1186/s12345-020-00001-x"))) == []
    fetcher = FakeFetcher({"https://api.springernature.com/": read("springer_401.json")})
    assert run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.1186/s12345-020-00001-x"))) == []


def test_springer_requests_are_paced_one_second_apart(monkeypatch):
    slept: list[float] = []
    now = [100.0]

    async def fake_sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(fts, "_sleep", fake_sleep)
    monkeypatch.setattr(fts, "_clock", lambda: now[0])
    fetcher = FakeFetcher({"https://api.springernature.com/": read("springer_oa_jats_empty.xml")})
    for _ in range(2):
        run(fts.official_fulltext_lookup(fetcher, SETTINGS, paper("10.1007/s00000-000-0000-0")))
    assert any(abs(s - 1.0) < 1e-6 for s in slept)


# --------------------------------------------------------------------------- CORE

def test_core_returns_repository_pdf_with_license_and_note_and_skips_disabled_outputs():
    fetcher = FakeFetcher({"https://api.core.ac.uk/": read("core_search_hit.json")})
    found = run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.1234/Example.2020.001")))
    assert len(found) == 1
    cand = found[0]
    assert cand["url"] == "https://core.ac.uk/download/222.pdf" and cand["format"] == "pdf"
    assert cand["provider"] == "core" and cand["api_scope"] is None
    assert cand["license"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Example University Repository" in cand["note"] and "verify" in cand["note"]
    assert CORE_KEY not in json.dumps(found)
    call = fetcher.calls[0]
    assert call["url"].startswith("https://api.core.ac.uk/v3/search/outputs/?q=doi%3A%2210.1234%2Fexample.2020.001%22")
    assert f"api_key={CORE_KEY}" in call["url"] and call["respect_robots"] is False
    assert call["scope_prefix"] == "https://api.core.ac.uk/v3/"


def test_core_without_download_or_without_match_yields_nothing():
    for name in ("core_search_no_download.json", "core_search_empty.json"):
        fetcher = FakeFetcher({"https://api.core.ac.uk/": read(name)})
        lookup = run(fts.official_fulltext_lookup(fetcher, SETTINGS, paper("10.1234/example.2020.001")))
        assert lookup["candidates"] == []
        assert next(r for r in lookup["sources"] if r["source"] == "core")["status"] == "no_open_access_record"


def test_core_rejects_foreign_download_hosts_and_doi_mismatch():
    payload = json.loads(read("core_search_hit.json"))
    payload["results"][1]["downloadUrl"] = "https://evil.example/download/222.pdf"
    payload["results"][2]["doi"] = "10.9999/other"
    fetcher = FakeFetcher({"https://api.core.ac.uk/": payload})
    assert run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.1234/example.2020.001"))) == []


def test_core_keyless_skips_without_any_request():
    fetcher = FakeFetcher({})
    lookup = run(fts.official_fulltext_lookup(fetcher, KEYLESS, paper("10.1234/example.2020.001")))
    assert lookup["candidates"] == [] and fetcher.calls == []
    row = next(r for r in lookup["sources"] if r["source"] == "core")
    assert row["status"] == "unconfigured" and "CORE_API_KEY" in row["reason"]


@pytest.mark.parametrize("status,code", [(401, "invalid_key"), (429, "rate_limited"), (500, "upstream_unavailable")])
def test_core_errors_hide_key_and_url(status, code):
    exc = CrawlerNetworkError(f"boom {CORE_KEY}", url=f"https://api.core.ac.uk/?api_key={CORE_KEY}",
                              status_code=status)
    fetcher = FakeFetcher({"https://api.core.ac.uk/": exc})
    lookup = run(fts.official_fulltext_lookup(fetcher, SETTINGS, paper("10.1234/example.2020.001")))
    assert next(r for r in lookup["sources"] if r["source"] == "core")["status"] == code
    assert CORE_KEY not in json.dumps(lookup)


def test_core_download_candidate_is_fetched_with_robots_respected():
    fetcher = FakeFetcher({"https://core.ac.uk/": b"%PDF-1.4"})
    cand = {"url": "https://core.ac.uk/download/222.pdf", "format": "pdf", "provider": "core", "api_scope": None}
    result = run(fts.fetch_official_candidate(fetcher, SETTINGS, cand))
    assert result.content == b"%PDF-1.4"
    assert fetcher.calls == [{"url": cand["url"], "respect_robots": True, "scope_prefix": None}]


# --------------------------------------------------------------------------- OSF

@pytest.mark.parametrize("prefix,service", [("10.31234", "PsyArXiv"), ("10.31235", "SocArXiv"),
                                           ("10.35542", "EdArXiv"), ("10.31219", "OSF Preprints")])
def test_osf_doi_prefixes_map_to_preprint_ids(prefix, service):
    assert fts._osf_id_of(paper(f"{prefix}/osf.io/ABC12")) == ("abc12", service)
    assert fts._osf_id_of(paper(f"https://doi.org/{prefix}/osf.io/abc12_v2")) == ("abc12_v2", service)


@pytest.mark.parametrize("doi", ["10.1234/osf.io/abc12", "10.31234/abc12", "10.31234/osf.io/abc", "10.31234/osf.io/../x1234",
                                 "10.31234/osf.io/abc12/extra"])
def test_non_osf_or_malformed_dois_are_not_osf_ids(doi):
    assert fts._osf_id_of(paper(doi)) is None


def test_osf_id_from_identifier_or_osf_url():
    assert fts._osf_id_of({"identifiers": {"osf": "abc12"}}) == ("abc12", "OSF")
    assert fts._osf_id_of({"identifiers": {}, "landing_url": "https://osf.io/preprints/psyarxiv/abc12_v1/"}) == (
        "abc12_v1", "OSF")
    assert fts._osf_id_of({"identifiers": {}, "landing_url": "https://evil.example/abc12"}) is None


def test_osf_public_pdf_preprint_yields_waterbutler_candidate_without_key():
    fetcher = FakeFetcher(osf_routes())
    found = run(fts.official_fulltext_candidates(fetcher, KEYLESS, paper("10.31234/osf.io/abc12_v1")))
    assert len(found) == 1
    cand = found[0]
    assert cand["url"] == WATERBUTLER and cand["format"] == "pdf" and cand["provider"] == "osf_preprints"
    assert cand["api_scope"] == "https://files.osf.io/v1/resources/"
    assert cand["license"].startswith("CC-By Attribution 4.0 International")
    assert "PsyArXiv" in cand["note"]
    api_calls = [c["url"] for c in fetcher.calls]
    assert api_calls == [f"https://api.osf.io/v2/preprints/abc12_v1/{FMT}",
                         f"https://api.osf.io/v2/files/{FILE_ID}/{FMT}",
                         f"https://api.osf.io/v2/licenses/{LICENSE_ID}/{FMT}"]
    assert all(c["respect_robots"] is False and c["scope_prefix"] == "https://api.osf.io/v2/" for c in fetcher.calls)
    assert not any("files.osf.io" in u for u in api_calls)  # nothing is downloaded during the lookup
    # The licence record is cached for later lookups.
    run(fts.official_fulltext_candidates(fetcher, KEYLESS, paper("10.31234/osf.io/abc12_v1")))
    assert sum("licenses" in c["url"] for c in fetcher.calls) == 1


def test_osf_candidate_download_uses_scope_without_robots():
    fetcher = FakeFetcher({"https://files.osf.io/": b"%PDF-1.7"})
    cand = {"url": WATERBUTLER, "format": "pdf", "provider": "osf_preprints",
            "api_scope": fts.OFFICIAL_API_SCOPES["osf_waterbutler_download"]}
    assert run(fts.fetch_official_candidate(fetcher, KEYLESS, cand)).content == b"%PDF-1.7"
    assert fetcher.calls[0]["respect_robots"] is False
    assert fetcher.calls[0]["scope_prefix"] == "https://files.osf.io/v1/resources/"
    cand_bad = dict(cand, url="https://files.osf.io/v2/other")
    with pytest.raises(fts.OfficialSourceError):
        run(fts.fetch_official_candidate(fetcher, KEYLESS, cand_bad))


SIGNED = ("https://idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com/cos-prod-osf-1-files-ash/"
          "abc123?response-content-disposition=attachment&X-Sig=SIGNEDSECRET")
OSF_CAND = {"url": WATERBUTLER, "format": "pdf", "provider": "osf_preprints",
            "api_scope": "https://files.osf.io/v1/resources/"}


def scope_error(target):
    return CrawlerNetworkError("URL or redirect left the requested crawl scope.", url=target,
                               code="redirect_out_of_scope")


def test_osf_download_follows_only_the_signed_storage_redirect_with_robots_respected():
    fetcher = FakeFetcher({WATERBUTLER: scope_error(SIGNED), "https://idvyorynw6xy.compat.": b"%PDF-1.7 body"})
    result = run(fts.fetch_official_candidate(fetcher, KEYLESS, OSF_CAND))
    assert result.content == b"%PDF-1.7 body"
    assert result.url == WATERBUTLER and "SIGNEDSECRET" not in result.url  # signed URL is not handed on
    first, second = fetcher.calls
    assert first["respect_robots"] is False and first["scope_prefix"] == "https://files.osf.io/v1/resources/"
    assert second["url"] == SIGNED and second["respect_robots"] is True
    assert second["scope_prefix"] == ("https://idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com/"
                                      "cos-prod-osf-1-files-ash/")


@pytest.mark.parametrize("target", [
    "https://evil.example/cos-prod-osf-1-files-ash/abc",
    "https://idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com/other-bucket/abc",
    "http://idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com/cos-prod-osf-1/abc",
    "https://idvyorynw6xy.compat.objectstorage.us-ashburn-1.oraclecloud.com.evil.example/cos-prod-osf-1/abc",
    "https://files.osf.io@evil.example/cos-prod-osf-1/abc",
])
def test_osf_download_refuses_any_other_redirect_target(target):
    fetcher = FakeFetcher({WATERBUTLER: scope_error(target)})
    with pytest.raises(fts.OfficialSourceError) as err:
        run(fts.fetch_official_candidate(fetcher, KEYLESS, OSF_CAND))
    assert err.value.code == "download_redirect_unsupported"
    assert len(fetcher.calls) == 1 and target not in str(err.value)


def test_osf_download_http_errors_are_sanitized():
    fetcher = FakeFetcher({WATERBUTLER: scope_error(SIGNED), "https://idvyorynw6xy.compat.": 403})
    with pytest.raises(fts.OfficialSourceError) as err:
        run(fts.fetch_official_candidate(fetcher, KEYLESS, OSF_CAND))
    assert err.value.code == "forbidden" and "SIGNEDSECRET" not in repr(err.value)


def test_osf_non_pdf_primary_file_is_not_offered():
    fetcher = FakeFetcher(osf_routes(file_name="osf_file_docx.json"))
    lookup = run(fts.official_fulltext_lookup(fetcher, KEYLESS, paper("10.31234/osf.io/abc12_v1")))
    assert lookup["candidates"] == []
    row = next(r for r in lookup["sources"] if r["source"] == "osf_preprints")
    assert row["status"] == "primary_file_not_pdf" and "docx" in row["reason"]


def test_osf_withdrawn_unpublished_and_missing_preprints_yield_nothing():
    base = json.loads(read("osf_preprint.json"))
    for field, value, status in (("date_withdrawn", "2021-01-01T00:00:00", "not_public"),
                                 ("is_published", False, "not_public"),
                                 ("reviews_state", "withdrawn", "not_public")):
        data = json.loads(json.dumps(base))
        data["data"]["attributes"][field] = value
        routes = osf_routes()
        routes["https://api.osf.io/v2/preprints/"] = data
        lookup = run(fts.official_fulltext_lookup(FakeFetcher(routes), KEYLESS, paper("10.31234/osf.io/abc12_v1")))
        assert lookup["candidates"] == []
        assert lookup["sources"][0]["status"] == status
    lookup = run(fts.official_fulltext_lookup(FakeFetcher({"https://api.osf.io/": 404}), KEYLESS,
                                              paper("10.31234/osf.io/zzzzz")))
    assert lookup["candidates"] == [] and lookup["sources"][0]["status"] == "no_public_preprint"


def test_osf_response_for_a_different_preprint_is_rejected():
    fetcher = FakeFetcher(osf_routes())
    lookup = run(fts.official_fulltext_lookup(fetcher, KEYLESS, paper("10.31234/osf.io/other")))
    assert lookup["candidates"] == [] and lookup["sources"][0]["status"] == "invalid_response"


def test_osf_download_link_must_match_documented_route_file_and_preprint():
    def lookup_with(**links):
        data = json.loads(read("osf_file_pdf.json"))
        data["data"]["links"].update(links)
        routes = osf_routes()
        routes[f"https://api.osf.io/v2/files/{FILE_ID}/"] = data
        return run(fts.official_fulltext_lookup(FakeFetcher(routes), KEYLESS, paper("10.31234/osf.io/abc12_v1")))

    other_file = "https://files.osf.io/v1/resources/abc12_v1/providers/osfstorage/" + "f" * 24
    other_resource = f"https://files.osf.io/v1/resources/zzzzz_v1/providers/osfstorage/{FILE_ID}"
    for bad in ({"move": other_file}, {"move": other_resource}, {"download": "https://evil.example/download/x1234/"},
                {"download": "https://osf.io/download/x1234/extra/"}):
        result = lookup_with(**bad)
        assert result["candidates"] == [] and result["sources"][0]["status"] == "no_download_link"
    guid = lookup_with(download="https://osf.io/download/kd94u/")  # live shape: GUID redirector + move
    assert [c["url"] for c in guid["candidates"]] == [WATERBUTLER]
    direct = lookup_with(download=WATERBUTLER, move="https://example.org/ignored")
    assert [c["url"] for c in direct["candidates"]] == [WATERBUTLER]


def test_osf_hourly_budget_stops_requests_before_the_limit():
    fetcher = FakeFetcher({"https://api.osf.io/": 404})
    fts._PACERS[fts.OSF].budget = 2
    for n in range(4):
        run(fts.official_fulltext_lookup(fetcher, KEYLESS, paper(f"10.31234/osf.io/abc1{n}")))
    assert len(fetcher.calls) == 2
    last = run(fts.official_fulltext_lookup(fetcher, KEYLESS, paper("10.31234/osf.io/abc19")))
    assert last["sources"][0]["status"] == "request_budget_exhausted"


# --------------------------------------------------------------------------- overall contract

def test_never_raises_on_bad_input_or_failing_fetcher():
    class Boom:
        async def fetch(self, *a, **k):
            raise RuntimeError(f"secret {SPRINGER_KEY}")

    for bad in (None, 5, "x", {}, {"identifiers": None}, {"identifiers": {"doi": 7}}):
        assert run(fts.official_fulltext_candidates(FakeFetcher({}), SETTINGS, bad)) == []
    lookup = run(fts.official_fulltext_lookup(Boom(), SETTINGS, paper("10.1186/s12345-020-00001-x")))
    assert lookup["candidates"] == [] and SPRINGER_KEY not in json.dumps(lookup)


def test_osf_dois_do_not_trigger_core_or_springer_lookups():
    fetcher = FakeFetcher(osf_routes())
    run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.31234/osf.io/abc12_v1")))
    assert all("api.osf.io" in c["url"] for c in fetcher.calls)


def test_every_returned_candidate_has_the_documented_shape():
    fetcher = FakeFetcher({"https://api.springernature.com/": read("springer_oa_jats_hit.xml"),
                           "https://api.core.ac.uk/": read("core_search_hit.json")})
    found = run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.1186/s12345-020-00001-x")))
    found += run(fts.official_fulltext_candidates(fetcher, SETTINGS, paper("10.1234/example.2020.001")))
    assert {c["provider"] for c in found} == {"springer_nature_open_access", "core"}
    for cand in found:
        assert {"url", "format", "provider", "api_scope", "license", "note"} <= set(cand)
        assert cand["format"] in {"jats_xml", "pdf", "html"}
        assert cand["api_scope"] is None or cand["api_scope"] in fts.OFFICIAL_API_SCOPES.values()
        assert "api_key" not in cand["url"] and SPRINGER_KEY not in json.dumps(cand)
