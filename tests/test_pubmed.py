import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers import pubmed
from local_crawler.providers.pubmed import EuropePMCProvider, PubMedProvider, PubMedProviderError


class NoWait:
    @asynccontextmanager
    async def turn(self):
        yield


@pytest.fixture(autouse=True)
def no_request_delays(monkeypatch):
    monkeypatch.setattr(pubmed, "_NCBI_GATE", NoWait())
    monkeypatch.setattr(pubmed, "_EPMC_GATE", NoWait())


class FakeFetcher:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.handler(url)
        if isinstance(result, Exception):
            raise result
        content = result if isinstance(result, bytes) else json.dumps(result).encode()
        return SimpleNamespace(content=content, status_code=200)


def epmc_item(pmid="12345", **overrides):
    return {
        "id": pmid, "source": "MED", "pmid": pmid, "pmcid": "PMC12345",
        "doi": "10.1234/example", "title": "Learning <i>and</i> memory",
        "authorList": {"author": [{"fullName": "Kim J"}, {"collectiveName": "Study Group"}]},
        "abstractText": "<h4>BACKGROUND</h4><p>Useful abstract.</p>",
        "pubYear": "2024", "firstPublicationDate": "2023-12-15",
        "isOpenAccess": "Y", "inEPMC": "Y", "license": "cc by",
        **overrides,
    }


def epmc_response(*items):
    return {"hitCount": len(items), "resultList": {"result": list(items)}}


def pubmed_xml(pmid="12345", *, doi="10.1234/example", pmcid="PMC12345"):
    return f'''<?xml version="1.0"?>
<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle//EN" "https://dtd.nlm.nih.gov/test.dtd">
<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>{pmid}</PMID>
<Article><ArticleTitle>Learning <i>and</i> memory</ArticleTitle>
<Journal><JournalIssue><PubDate><Year>2024</Year><Month>Jan</Month></PubDate></JournalIssue></Journal>
<Abstract><AbstractText Label="METHODS">Safe <b>metadata</b>.</AbstractText><AbstractText Label="RESULTS">Result.</AbstractText></Abstract>
<AuthorList><Author><ForeName>Jane</ForeName><LastName>Kim</LastName></Author><Author><CollectiveName>Study Group</CollectiveName></Author></AuthorList>
</Article></MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType="pubmed">{pmid}</ArticleId><ArticleId IdType="doi">{doi}</ArticleId><ArticleId IdType="pmc">{pmcid}</ArticleId></ArticleIdList></PubmedData>
</PubmedArticle></PubmedArticleSet>'''.encode()


@pytest.mark.parametrize("label", ["Retraction of Publication", "Retraction Notice"])
def test_pubmed_retraction_notice_targets_original_and_has_no_self_retraction_claim(label):
    xml = pubmed_xml("30").replace(
        b"</Article></MedlineCitation>",
        f"""<PublicationTypeList><PublicationType UI="D016440">{label}</PublicationType></PublicationTypeList>
        </Article><CommentsCorrectionsList><CommentsCorrections RefType="RetractionOf">
        <RefSource>Work cited by notice.</RefSource><PMID Version="1">20</PMID>
        </CommentsCorrections></CommentsCorrectionsList></MedlineCitation>""".encode(),
    )
    records, warnings = pubmed._pubmed_records(xml)
    assert not warnings
    claim, = records[0]["publication_status_claims"]
    assert claim["value"] == label and claim["mesh_ui"] == "D016440"
    assert claim["publication_role"] == "retraction_notice" and "is_retracted" not in claim
    relation, = records[0]["publication_update_relations"]
    assert relation["type"] == "RetractionOf"
    assert relation["source_identifiers"] == {"pmid": "30"}
    assert relation["target_identifiers"] == {"pmid": "20"}
    assert relation["record_id"] == claim["record_id"] == "pmid:30"


def test_pubmed_marks_known_retracted_article_and_preserves_erratum_citation_without_pmid():
    xml = pubmed_xml("20").replace(
        b"</Article></MedlineCitation>",
        b"""<PublicationTypeList><PublicationType UI="D016441">Retracted Publication</PublicationType></PublicationTypeList>
        </Article><CommentsCorrectionsList>
        <CommentsCorrections RefType="RetractionIn"><RefSource>Notice.</RefSource><PMID>30</PMID></CommentsCorrections>
        <CommentsCorrections RefType="ErratumIn"><RefSource>Correction citation.</RefSource><Note>Page 7.</Note></CommentsCorrections>
        <CommentsCorrections RefType="Invalid"><RefSource>Ignore unsupported link.</RefSource></CommentsCorrections>
        </CommentsCorrectionsList></MedlineCitation>""",
    )
    records, _ = pubmed._pubmed_records(xml)
    record, = records
    assert [(c["value"], c["is_retracted"]) for c in record["publication_status_claims"]] == [
        ("Retracted Publication", True), ("RetractionIn", True),
    ]
    notice, erratum = record["publication_update_relations"]
    assert notice["source_identifiers"] == {"pmid": "20"} and notice["target_identifiers"] == {"pmid": "30"}
    assert erratum["type"] == "ErratumIn" and erratum["target_identifiers"] == {}
    assert erratum["target_citation"] == "Correction citation." and erratum["note"] == "Page 7."
    assert notice["retrieved_at"] == record["provenance"]["retrieved_at"]


def test_pubmed_erratum_is_a_correction_and_unreported_status_is_unknown():
    xml = pubmed_xml("30").replace(
        b"</Article></MedlineCitation>",
        b"""<PublicationTypeList><PublicationType UI="D016425">Published Erratum</PublicationType></PublicationTypeList>
        </Article><CommentsCorrectionsList><CommentsCorrections RefType="ErratumFor">
        <RefSource>Article corrected by erratum.</RefSource><PMID>20</PMID>
        </CommentsCorrections></CommentsCorrectionsList></MedlineCitation>""",
    )
    records, _ = pubmed._pubmed_records(xml)
    claim, = records[0]["publication_status_claims"]
    assert claim["publication_role"] == "correction_notice" and "is_retracted" not in claim
    relation, = records[0]["publication_update_relations"]
    assert relation["type"] == "ErratumFor" and relation["target_identifiers"] == {"pmid": "20"}
    ordinary, _ = pubmed._pubmed_records(pubmed_xml())
    assert "publication_status_claims" not in ordinary[0]


@pytest.mark.asyncio
async def test_epmc_normalization_and_verified_xml_only():
    fetcher = FakeFetcher(lambda _: epmc_response(epmc_item()))
    result = await EuropePMCProvider(fetcher).search("memory", limit=3, year_from=2020, year_to=2024, open_access_only=True)
    record = result["results"][0]
    assert record["title"] == "Learning and memory"
    assert record["authors"] == ["Kim J", "Study Group"]
    assert record["abstract"] == "BACKGROUND Useful abstract."
    assert record["year"] == 2024 and record["published_at"] == "2023-12-15"
    assert record["identifiers"]["pmcid"] == "PMC12345"
    assert record["fulltext_urls"] == [{"url": pubmed.EPMC_BASE + "PMC12345/fullTextXML", "format": "jats_xml", "source": "europepmc", "access": "open", "license": "cc by"}]
    assert record["open_access"] is True
    url, kwargs = fetcher.calls[0]
    query = parse_qs(urlsplit(url).query)["query"][0]
    assert "PUB_YEAR:[2020 TO 2024]" in query and "OPEN_ACCESS:Y" in query
    assert kwargs == {"respect_robots": False, "scope_prefix": pubmed.EPMC_BASE}
    assert len(fetcher.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"isOpenAccess": "N"}, {"isOpenAccess": None}, {"inEPMC": "N"}, {"pmcid": "../../private"}])
async def test_pmc_id_or_pdf_flag_alone_never_claims_oa_fulltext(changes):
    fetcher = FakeFetcher(lambda _: epmc_response(epmc_item(hasPDF="Y", **changes)))
    result = await EuropePMCProvider(fetcher).search("memory")
    assert result["results"][0]["fulltext_urls"] == []


@pytest.mark.asyncio
async def test_epmc_resolve_exact_identifier_only():
    fetcher = FakeFetcher(lambda _: epmc_response(epmc_item(), epmc_item("54321", doi="10.1234/other")))
    result = await EuropePMCProvider(fetcher).resolve("doi:10.1234/example")
    assert len(result["results"]) == 1
    query = parse_qs(urlsplit(fetcher.calls[0][0]).query)["query"][0]
    assert query == 'DOI:"10.1234/example"'


@pytest.mark.asyncio
async def test_unsupported_resolve_uses_no_network():
    fetcher = FakeFetcher(lambda _: pytest.fail("must not fetch"))
    for provider in (EuropePMCProvider(fetcher), PubMedProvider(fetcher)):
        result = await provider.resolve("arxiv:1706.03762")
        assert result["results"] == [] and result["warnings"]


@pytest.mark.asyncio
async def test_pubmed_search_batch_metadata_and_oa_provenance():
    def handler(url):
        if "esearch.fcgi" in url:
            return {"esearchresult": {"idlist": ["12345"], "count": "1"}}
        if "efetch.fcgi" in url:
            return pubmed_xml()
        return epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search("memory", year_from=2020, year_to=2025, open_access_only=True)
    record = result["results"][0]
    assert record["authors"] == ["Jane Kim", "Study Group"]
    assert record["published_at"] == "2024-01"  # Do not invent a day.
    assert record["abstract"] == "METHODS: Safe metadata.\n\nRESULTS: Result."
    assert record["source_engine"] == "pubmed"
    assert record["provenance"]["fulltext_discovery"]["provider"] == "europepmc"
    assert record["fulltext_urls"][0]["format"] == "jats_xml"
    assert len(fetcher.calls) == 3
    params = parse_qs(urlsplit(fetcher.calls[0][0]).query)
    assert params["mindate"] == ["2020"] and params["maxdate"] == ["2025"]
    assert '"pubmed pmc"[sb]' in params["term"][0]
    assert "api_key" not in params


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "has_warning"), [
    (b"<PubmedArticleSet/>", False),
    (pubmed_xml("54321"), True),
])
async def test_pubmed_does_not_enrich_when_efetch_yields_no_requested_article(raw, has_warning):
    def handler(url):
        assert "efetch.fcgi" in url
        return raw

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).resolve("pmid:12345")
    assert result["results"] == []
    assert bool(result["warnings"]) is has_warning
    assert len(fetcher.calls) == 1
    assert fetcher.calls[0][0].startswith(pubmed.EUTILS_BASE)


@pytest.mark.asyncio
async def test_pubmed_oa_failure_keeps_metadata_without_false_claims():
    def handler(url):
        if "efetch.fcgi" in url:
            return pubmed_xml()
        return CrawlerNetworkError("secret-query-url", status_code=503, url="https://secret.example/?api_key=SECRET")

    result = await PubMedProvider(FakeFetcher(handler)).resolve("pmid:12345")
    assert len(result["results"]) == 1
    assert result["results"][0]["open_access"] is None
    assert result["results"][0]["fulltext_urls"] == []
    assert result["errors"][0]["code"] == "upstream_unavailable"
    assert "SECRET" not in json.dumps(result) and "secret-query-url" not in json.dumps(result)


@pytest.mark.asyncio
async def test_pubmed_oa_only_withholds_unverified_candidates():
    def handler(url):
        if "esearch.fcgi" in url:
            return {"esearchresult": {"idlist": ["12345"], "count": "1"}}
        if "efetch.fcgi" in url:
            return pubmed_xml()
        return epmc_response(epmc_item(isOpenAccess="N"))

    result = await PubMedProvider(FakeFetcher(handler)).search("memory", open_access_only=True)
    assert result["results"] == []


@pytest.mark.asyncio
async def test_pmc_resolution_uses_official_mapping_then_pubmed():
    def handler(url):
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).resolve("pmcid:PMC12345")
    assert result["results"][0]["id"] == "pmid:12345"
    assert "PMCID%3APMC12345" in fetcher.calls[0][0]
    assert all("pmc.ncbi.nlm.nih.gov/articles" not in url for url, _ in fetcher.calls)


@pytest.mark.asyncio
async def test_empty_search_does_not_fetch_metadata_or_oa():
    fetcher = FakeFetcher(lambda _: {"esearchresult": {"idlist": [], "count": "0"}})
    result = await PubMedProvider(fetcher).search("no such result")
    assert result["results"] == [] and len(fetcher.calls) == 1


@pytest.mark.asyncio
async def test_xml_entities_are_rejected_and_external_dtd_not_loaded():
    malicious = b'<!DOCTYPE PubmedArticleSet [<!ENTITY x SYSTEM "file:///private">]><PubmedArticleSet>&x;</PubmedArticleSet>'
    fetcher = FakeFetcher(lambda _: malicious)
    with pytest.raises(PubMedProviderError, match="invalid_or_unsafe_xml"):
        await PubMedProvider(fetcher).resolve("pmid:12345")
    # The normal EFetch fixture has a legitimate external DTD; no DTD fetch occurs.
    records, _ = pubmed._pubmed_records(pubmed_xml())
    assert records[0]["title"] == "Learning and memory"


@pytest.mark.asyncio
@pytest.mark.parametrize("data,code", [
    ({"errCode": 429, "errMsg": "SECRET"}, "rate_limited"),
    ({"errCode": 404, "errMsg": "SECRET"}, "upstream_error"),
    ({"unexpected": []}, "invalid_result_shape"),
    (b"not JSON SECRET", "invalid_json_response"),
])
async def test_epmc_http_200_error_envelopes_are_not_empty_success(data, code):
    with pytest.raises(PubMedProviderError) as caught:
        await EuropePMCProvider(FakeFetcher(lambda _: data)).search("memory")
    assert caught.value.code == code and "SECRET" not in str(caught.value)


@pytest.mark.asyncio
async def test_429_is_structured_and_secrets_are_redacted():
    fetcher = FakeFetcher(lambda _: CrawlerNetworkError("https://example.com?api_key=SECRET", status_code=429))
    with pytest.raises(PubMedProviderError) as caught:
        await PubMedProvider(fetcher, email="owner@example.com").search("memory")
    assert caught.value.as_dict() == {"provider": "pubmed", "code": "rate_limited", "status_code": 429, "retryable": True}
    assert "SECRET" not in str(caught.value) and "owner@example.com" not in str(caught.value)


def test_nonempty_key_is_explicitly_unsupported_without_echo():
    with pytest.raises(ValueError) as caught:
        PubMedProvider(None, api_key="SECRET")
    assert "SECRET" not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [{"limit": 0}, {"limit": True}, {"limit": 101}, {"year_from": 2030, "year_to": 2020}, {"year_from": "2020"}, {"open_access_only": "yes"}])
async def test_invalid_search_options_do_not_fetch(kwargs):
    fetcher = FakeFetcher(lambda _: pytest.fail("must not fetch"))
    for provider in (PubMedProvider(fetcher), EuropePMCProvider(fetcher)):
        with pytest.raises(ValueError):
            await provider.search("memory", **kwargs)


@pytest.mark.asyncio
async def test_process_gate_spaces_failed_attempt_and_releases_on_cancel():
    now = [0.0]
    waits = []

    async def sleep(delay):
        waits.append(delay)
        now[0] += delay

    gate = pubmed._RequestGate(0.34, clock=lambda: now[0], sleep=sleep)
    with pytest.raises(RuntimeError):
        async with gate.turn():
            raise RuntimeError("failed request")
    async with gate.turn():
        pass
    assert waits == [0.34]
    with pytest.raises(asyncio.CancelledError):
        async with gate.turn():
            raise asyncio.CancelledError()
    assert not gate.lock.locked()


@pytest.mark.asyncio
async def test_invalid_epmc_record_is_skipped_without_breaking_valid_results():
    fetcher = FakeFetcher(lambda _: epmc_response({"id": "../../../", "source": "MED", "title": "Bad"}, epmc_item(firstPublicationDate=None, pubYear="bad")))
    result = await EuropePMCProvider(fetcher).search("memory")
    assert len(result["results"]) == 1
    assert result["results"][0]["published_at"] is None and result["results"][0]["year"] is None
    assert result["warnings"]


@pytest.mark.asyncio
async def test_invalid_author_shapes_preserve_other_metadata():
    items = [epmc_item(authorList={"author": None}),
             epmc_item("54321", authorList={"author": [{"firstName": 123, "lastName": "Kim"}, {"collectiveName": "Group"}]})]
    result = await EuropePMCProvider(FakeFetcher(lambda _: epmc_response(*items))).search("memory")
    assert result["results"][0]["authors"] == []
    assert result["results"][1]["authors"] == ["Kim", "Group"]


@pytest.mark.asyncio
async def test_conflicting_provider_ids_are_not_attached_to_other_paper():
    response = epmc_response(epmc_item(pmid="99999", id="12345"), epmc_item())
    result = await EuropePMCProvider(FakeFetcher(lambda _: response)).search("memory")
    assert len(result["results"]) == 1 and result["results"][0]["id"] == "pmid:12345"
    assert result["warnings"]


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"doi": "10.1234/other"}, {"pmcid": "PMC99999"}])
async def test_pubmed_oa_enrichment_withholds_conflicting_identifiers(changes):
    def handler(url):
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item(**changes))
    result = await PubMedProvider(FakeFetcher(handler)).resolve("pmid:12345")
    assert result["results"][0]["fulltext_urls"] == []
    assert result["results"][0]["open_access"] is None
    assert any("conflict" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_invalid_publication_day_falls_back_with_accurate_provenance():
    response = epmc_response(epmc_item(firstPublicationDate="2024-99-99"))
    result = await EuropePMCProvider(FakeFetcher(lambda _: response)).search("memory")
    record = result["results"][0]
    assert record["published_at"] == "2024"
    assert record["provenance"]["date_source"] == "pubYear"


@pytest.mark.asyncio
async def test_epmc_opaque_cursor_round_trip_does_not_stop_on_short_page():
    response = epmc_response(epmc_item()) | {"nextCursorMark": "AbC+/=="}
    fetcher = FakeFetcher(lambda _: response)
    result = await EuropePMCProvider(fetcher).search("memory", limit=100, cursor_mark="previous/==")
    assert result["next_cursor_mark"] == "AbC+/=="
    assert result["has_more"] is True
    assert parse_qs(urlsplit(fetcher.calls[0][0]).query)["cursorMark"] == ["previous/=="]
    repeated = await EuropePMCProvider(fetcher).search("memory", cursor_mark="AbC+/==")
    assert repeated["has_more"] is False


@pytest.mark.asyncio
async def test_epmc_does_not_invent_publisher_from_journal():
    response = epmc_response(epmc_item(journalInfo={"journal": {"title": "Journal of memory"}}))
    result = await EuropePMCProvider(FakeFetcher(lambda _: response)).search("memory")
    assert result["results"][0]["journal"] == "Journal of memory"
    assert result["results"][0]["publisher"] is None
