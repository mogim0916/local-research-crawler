import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.network import CrawlerNetworkError
from local_crawler.providers import pubmed
from local_crawler.providers.pubmed import EuropePMCProvider, PubMedProvider, PubMedProviderError


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def no_request_delays(monkeypatch):
    # Real gates (so cooldown logic is exercised) without inter-request spacing.
    monkeypatch.setattr(pubmed, "_NCBI_GATE", pubmed._RequestGate(0.0, cooldown=30.0))
    monkeypatch.setattr(pubmed, "_EPMC_GATE", pubmed._RequestGate(0.0, cooldown=60.0))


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


_QUERY_LOSS_CASES = json.loads(
    (Path(__file__).parent / "fixtures/scholarly_apis/pubmed_query_loss.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _QUERY_LOSS_CASES, ids=["ko-dates-only", "de-topic-dropped"])
async def test_pubmed_observed_query_loss_skips_all_followup_fetches(case):
    def handler(url):
        assert "esearch.fcgi" in url, "degraded candidates must not reach EFetch or OA"
        return case["response"]

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(
        case["query"], year_from=case["year_from"], open_access_only=True
    )
    assert result["results"] == [] and result["warnings"]
    assert "errors" not in result  # Semantic loss is not a provider outage.
    assert result["hit_count"] == case["response"]["esearchresult"]["count"]
    assert "withheld" in result["hit_count_scope"]
    diagnostics = result["query_diagnostics"]
    assert diagnostics["status"] == "query_degraded"
    assert diagnostics["reason"] == case["expected_reason"]
    assert diagnostics["query_translation"] == case["response"]["esearchresult"]["querytranslation"]
    assert diagnostics["ignored_terms"] and diagnostics["followup_skipped"] is True
    assert len(fetcher.calls) == 1
    term = parse_qs(urlsplit(fetcher.calls[0][0]).query)["term"][0]
    assert case["query"] in term  # No automatic translation or spelling correction.


@pytest.mark.asyncio
@pytest.mark.parametrize("query,translation", [
    ('Arbeitsgedächtnistraining AND (memory OR transfer)',
     '"memory"[All Fields] OR "transfer"[All Fields]'),
    ('Arbeitsgedächtnistraining AND transfer NOT animals',
     '"transfer"[All Fields] NOT "animals"[All Fields]'),
])
async def test_pubmed_required_topic_loss_is_not_excused_by_unrelated_boolean_operator(query, translation):
    # ASTRA-04's two independent synthetic reproductions, kept as regressions.
    def handler(url):
        assert "esearch.fcgi" in url, "withheld candidates must not reach EFetch or OA"
        return {"esearchresult": {
            "idlist": ["12345"], "count": "1", "querytranslation": translation,
            "errorlist": {"phrasesnotfound": ["Arbeitsgedachtnistraining"]},
        }}

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(query)
    assert result["query_diagnostics"]["status"] == "query_degraded"
    assert result["query_diagnostics"]["reason"] == "topic_terms_ignored"
    assert result["query_diagnostics"]["followup_skipped"] is True
    assert result["results"] == [] and len(fetcher.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unit", ["days", "months", "years"])
@pytest.mark.parametrize("tag,date_field", [
    ("dp", "Date - Publication"), ("pdat", "Date - Publication"),
    ("edat", "Date - Entrez"), ("crdt", "Date - Create"),
])
async def test_pubmed_relative_date_only_keeps_candidates_and_original_request(unit, tag, date_field):
    # Includes both independent round-one failures: last 5 years[dp] / days[edat].
    query = f'"last 5 {unit}"[{tag}]'
    start = {"days": "2026/12/01", "months": "2026/07/06", "years": "2021/12/06"}[unit]
    translation = f'{start}:2026/12/06[{date_field}]'

    def handler(url):
        if "esearch.fcgi" in url:
            assert parse_qs(urlsplit(url).query)["term"] == [f"({query})"]
            return {"esearchresult": {
                "idlist": ["12345"], "count": "1", "querytranslation": translation,
            }}
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(query)
    assert result["query_diagnostics"]["status"] == "ok"
    assert result["query_diagnostics"]["query_translation"] == translation
    assert result["query_diagnostics"]["followup_skipped"] is False
    assert len(result["results"]) == 1 and len(fetcher.calls) == 3


@pytest.mark.parametrize("query", [
    '"last 1 year"[dp]', '"last 1 year"[pdat]', '"LAST 5 YEARS" [PDAT]',
    '"last year"[dp]', '"last year"[pdat]',
    '"last 5 years"[dp] OR "last 5 days"[edat]',
    '"last 5 years"[dp] NOT "last 5 days"[edat]',
    '"2020/01/01"[dp]', '2020[pdat]', '2020/01:2026/12[edat]',
])
def test_pubmed_date_only_aliases_and_boolean_filters_have_no_topic_to_lose(query):
    diagnostics = pubmed._pubmed_query_diagnostics(query, {
        "querytranslation": '2021/12/06:2026/12/06[Date - Publication]',
    })
    assert diagnostics["status"] == "ok"
    assert diagnostics["followup_skipped"] is False
    assert pubmed._query_words(query) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("query,translation,ignored,lost", [
    ('memory AND "last 5 years"[dp]', '"memory"[All Fields]', [], False),
    ('memory "last 5 days"[edat]', '"memory"[All Fields]', [], False),
    ('memory NOT "last 5 months"[crdt]', '"memory"[All Fields]', [], False),
    ('memory AND "last 5 years"[pdat]', '2021/12/06:2026/12/06[Date - Publication]', [], True),
    ('memory "last 5 days"[edat]', '2026/12/01:2026/12/06[Date - Entrez]', [], True),
    ('memory NOT "last 5 months"[crdt]', '2026/07/06:2026/12/06[Date - Create]', [], True),
    ('memory OR "last 5 years"[dp]', '2021/12/06:2026/12/06[Date - Publication]', ["memory"], False),
    ('(memory OR transfer) AND "last 5 years"[dp]', '"animals"[All Fields]',
     ["memory", "transfer"], True),
    ('(memory OR transfer) AND "last 5 years"[dp]', '"transfer"[All Fields]', ["memory"], False),
    ('memory AND transfer NOT "last 5 days"[edat]', '"transfer"[All Fields]', ["memory"], True),
    ('"last 5 years"[ti]', '2021/12/06:2026/12/06[Date - Publication]', [], True),
    ('"last 5 years"', '2021/12/06:2026/12/06[Date - Publication]', [], True),
])
async def test_pubmed_relative_date_does_not_hide_positive_topic_loss(query, translation, ignored, lost):
    def handler(url):
        if "esearch.fcgi" in url:
            assert parse_qs(urlsplit(url).query)["term"] == [f"({query})"]
            return {"esearchresult": {
                "idlist": ["12345"], "count": "1", "querytranslation": translation,
                "errorlist": {"phrasesnotfound": ignored} if ignored else {},
            }}
        assert not lost
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(query)
    diagnostics = result["query_diagnostics"]
    assert diagnostics["status"] == ("query_degraded" if lost else "warning" if ignored else "ok")
    assert diagnostics["followup_skipped"] is lost
    assert diagnostics["query_translation"] == translation
    assert len(result["results"]) == (0 if lost else 1)
    assert len(fetcher.calls) == (1 if lost else 3)


@pytest.mark.parametrize("query", [
    '"last 5 years"[ti]', '"last 5 years"[Title/Abstract]', '"last 5 years"',
    'last 5 years', '"last 5 weeks"[dp]', '"last several years"[dp]',
    '"over the last 5 years"[dp]',
    '"last year"[ti]', '"last year"',
])
def test_pubmed_only_documented_relative_date_atoms_are_removed_from_comparison(query):
    assert "last" in pubmed._query_words(query)


@pytest.mark.asyncio
@pytest.mark.parametrize("query,required", [
    ("Arbeitsgedächtnistraining OR memory", False),
    ("memory NOT Arbeitsgedächtnistraining", False),
    ("memory NOT (Arbeitsgedächtnistraining AND transfer)", False),
    ("memory AND (transfer OR Arbeitsgedächtnistraining)", False),
    ("Arbeitsgedächtnistraining AND memory OR transfer", False),
    ("Arbeitsgedächtnistraining OR memory AND transfer", False),
    ("memory OR transfer AND Arbeitsgedächtnistraining", True),
    ("memory NOT transfer AND Arbeitsgedächtnistraining", True),
    ("Arbeitsgedächtnistraining AND memory NOT (transfer OR animals)", True),
    ("(Arbeitsgedächtnistraining AND memory) OR (transfer AND Arbeitsgedächtnistraining)", True),
    ("Arbeitsgedächtnistraining (memory OR transfer)", True),
    ("Arbeitsgedächtnistraining memory NOT animals", True),
    ('"Arbeitsgedächtnistraining OR memory" AND transfer', True),
    ("Arbeitsgedächtnistraining[Title/Abstract] AND (memory OR transfer)", True),
    ("memory NOT animals[Title] Arbeitsgedächtnistraining[Title]", True),
    ("Arbeitsgedächtnistraining[OR] AND transfer", True),
    ("Arbeitsgedächtnistraining & (memory | transfer)", True),
    ("Arbeitsgedächtnistraining or memory", True),
    ("Arbeitsgedächtnistraining AND #1", True),
])
async def test_pubmed_boolean_scope_controls_withholding_and_followups(query, required):
    def handler(url):
        if "esearch.fcgi" in url:
            return {"esearchresult": {
                "idlist": ["12345"], "count": "1",
                "querytranslation": '"memory"[All Fields] AND "transfer"[All Fields]',
                "errorlist": {"phrasesnotfound": ["Arbeitsgedachtnistraining"]},
            }}
        assert not required
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(query)
    assert result["query_diagnostics"]["status"] == ("query_degraded" if required else "warning")
    assert result["query_diagnostics"]["followup_skipped"] is required
    assert len(result["results"]) == (0 if required else 1)
    assert len(fetcher.calls) == (1 if required else 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("query,ignored,translation,lost", [
    ("(xray OR yarrow) NOT animals", ["xray", "yarrow"], '"animals"[All Fields]', True),
    ("(xray OR yarrow) NOT animals", ["xray"], '"yarrow"[All Fields] NOT "animals"[All Fields]', False),
    ("(xray OR yarrow) AND memory", ["xray", "yarrow"], '"memory"[All Fields]', True),
    ("(xray OR yarrow) AND memory", ["xray"], '"yarrow"[All Fields] AND "memory"[All Fields]', False),
    ("xray OR (yarrow AND memory)", ["xray", "yarrow"], '"memory"[All Fields]', True),
    ("xray OR (yarrow AND memory)", ["xray"], '"yarrow"[All Fields] AND "memory"[All Fields]', False),
    ("xray OR (yarrow AND memory)", ["yarrow"], '"xray"[All Fields] OR "memory"[All Fields]', False),
    ("xray OR (yarrow AND memory)", ["xray", "memory"], '"yarrow"[All Fields]', True),
    ("xray OR yarrow AND memory", ["memory"], '"xray"[All Fields] OR "yarrow"[All Fields]', True),
    ("xray AND yarrow OR memory", ["yarrow"], '"xray"[All Fields] OR "memory"[All Fields]', False),
    ("xray AND yarrow OR memory", ["yarrow", "memory"], '"xray"[All Fields]', True),
    ("(xray OR yarrow) NOT (memory AND transfer)", ["memory", "transfer"],
     '"xray"[All Fields] OR "yarrow"[All Fields]', False),
    ("xray OR #1", ["xray"], '"memory"[All Fields]', False),
    ("xray AND #1", ["xray"], '"memory"[All Fields]', True),
    ("(xray OR yarrow)[Title]", ["xray", "yarrow"], '"memory"[All Fields]', False),
    ("xray AND (memory OR transfer)[Title]", ["xray"], '"memory"[All Fields]', True),
])
async def test_pubmed_lost_positive_clauses_respect_boolean_structure(query, ignored, translation, lost):
    def handler(url):
        if "esearch.fcgi" in url:
            return {"esearchresult": {
                "idlist": ["12345"], "count": "1", "querytranslation": translation,
                "errorlist": {"phrasesnotfound": ignored},
            }}
        assert not lost
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(query)
    assert result["query_diagnostics"]["status"] == ("query_degraded" if lost else "warning")
    assert result["query_diagnostics"]["followup_skipped"] is lost
    assert len(result["results"]) == (0 if lost else 1)
    assert len(fetcher.calls) == (1 if lost else 3)


@pytest.mark.parametrize("query,reason", [
    ("memory AND", "invalid_boolean_structure"),
    ("NOT memory", "invalid_boolean_structure"),
    ("memory AND (transfer OR animals", "unbalanced_parentheses"),
    ("memory)", "unbalanced_parentheses"),
    ('"memory OR transfer', "unbalanced_quote_or_field"),
    ("memory[Title", "unbalanced_quote_or_field"),
    ("memory]", "unbalanced_quote_or_field"),
    ("#1 OR memory", "unsupported_query_atom"),
    ("mem* OR transfer", "unsupported_query_atom"),
    ('"memory transfer"[tiab:~3]', "unsupported_query_atom"),
    ("1:10[Volume]", "unsupported_query_atom"),
    ("(memory OR transfer)[Title]", "unsupported_query_atom"),
    ("(" * 66 + "memory" + ")" * 66, "nesting_limit"),
    ("x|" * 256 + "x", "token_limit"),
])
def test_pubmed_uncertain_syntax_is_explicit_without_guessing(query, reason):
    diagnostics = pubmed._pubmed_query_diagnostics(query, {
        "querytranslation": '"transfer"[All Fields]',
    })
    assert diagnostics["status"] == "warning"
    assert diagnostics["reason"] == "query_syntax_unverified"
    assert diagnostics["syntax_status"] == "unverified"
    assert diagnostics["syntax_reason"] == reason
    assert diagnostics["followup_skipped"] is False


def test_pubmed_all_or_alternatives_lost_to_filters_are_withheld():
    diagnostics = pubmed._pubmed_query_diagnostics("memory OR transfer", {
        "querytranslation": '2020/01/01:2025/12/31[Date - Publication]',
    })
    assert diagnostics["status"] == "query_degraded"
    assert diagnostics["reason"] == "filters_only_translation"


@pytest.mark.parametrize("query", ["#1", '"memory transfer"[tiab:~3]', "mem*"])
def test_pubmed_uninterpreted_atoms_cannot_prove_filters_only_loss(query):
    diagnostics = pubmed._pubmed_query_diagnostics(query, {
        "querytranslation": '2020/01/01:2025/12/31[Date - Publication]',
    })
    assert diagnostics["status"] == "warning"
    assert diagnostics["syntax_status"] == "unverified"
    assert diagnostics["followup_skipped"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("query,translation,mappings,errors,status", [
    ("memory training", '"memory"[MeSH Terms] AND "training"[All Fields]', [], {}, "ok"),
    ("heart attack", '"myocardial infarction"[MeSH Terms]', [
        {"from": "heart attack", "to": '"myocardial infarction"[MeSH Terms]'},
    ], {}, "ok"),
    ("heart attack", '"myocardial infarction"[MeSH Terms]', [
        {"from": "heart attack", "to": '"myocardial infarction"[MeSH Terms]'},
    ], {"phrasesnotfound": ["heart attack"]}, "warning"),
    ('"Memory, Short-Term"[MeSH Terms]', '"Memory, Short-Term"[MeSH Terms]', [], {}, "ok"),
    ('Smith[Author] AND "working memory"[Title/Abstract]',
     '"Smith"[Author] AND ("working"[Title/Abstract] AND "memory"[Title/Abstract])',
     [], {"phrasesnotfound": ["working memory"]}, "warning"),
    ('"10.1234/example"[doi]', '"10.1234/example"[Article Identifier]', [], {}, "ok"),
    ('"10.1234/example:(memory)*#~"[doi]',
     '"10.1234/example:(memory)*#~"[Article Identifier]', [], {}, "ok"),
    ('"memory: transfer"[Title]', '"memory: transfer"[Title]', [], {}, "ok"),
    ('heart attack AND (memory OR transfer)',
     '"myocardial infarction"[MeSH Terms] AND ("memory"[All Fields] OR "transfer"[All Fields])',
     [{"from": "heart attack", "to": '"myocardial infarction"[MeSH Terms]'}],
     {"phrasesnotfound": ["heart attack"]}, "warning"),
    ("the memory", '"memory"[All Fields]', [], {"phrasesnotfound": ["the"]}, "warning"),
    ("memory", '"memory"[All Fields]', [], {"fieldsnotfound": ["unknown"]}, "warning"),
    ("working memory", '"working"[All Fields] AND "memory"[All Fields]', [],
     {"phrasesnotfound": ["working memory"]}, "warning"),
    ("Arbeitsgedächtnistraining OR Transfer", '"transfer"[All Fields]', [],
     {"phrasesnotfound": ["Arbeitsgedachtnistraining"]}, "warning"),
    ("Transfer NOT Arbeitsgedächtnistraining", '"transfer"[All Fields]', [],
     {"phrasesnotfound": ["Arbeitsgedachtnistraining"]}, "warning"),
    ('2020[pdat]', '2020/01/01:2020/12/31[Date - Publication]', [], {}, "ok"),
])
async def test_pubmed_query_diagnostics_preserve_valid_queries(
    query, translation, mappings, errors, status
):
    def handler(url):
        if "esearch.fcgi" in url:
            return {"esearchresult": {
                "idlist": ["12345"], "count": "1", "querytranslation": translation,
                "translationset": mappings, "errorlist": errors,
            }}
        if "efetch.fcgi" in url:
            return pubmed_xml()
        return epmc_response(epmc_item())

    fetcher = FakeFetcher(handler)
    result = await PubMedProvider(fetcher).search(query)
    assert len(result["results"]) == 1 and len(fetcher.calls) == 3
    assert result["query_diagnostics"]["status"] == status
    assert result["query_diagnostics"]["followup_skipped"] is False


@pytest.mark.asyncio
async def test_pubmed_doi_resolution_keeps_exact_match_after_translation():
    def handler(url):
        if "esearch.fcgi" in url:
            assert '[doi]' in parse_qs(urlsplit(url).query)["term"][0]
            return {"esearchresult": {
                "idlist": ["12345"], "querytranslation": '"10.1234/example"[Article Identifier]',
            }}
        return pubmed_xml() if "efetch.fcgi" in url else epmc_response(epmc_item())

    result = await PubMedProvider(FakeFetcher(handler)).resolve("doi:10.1234/example")
    assert len(result["results"]) == 1
    assert result["query_diagnostics"]["status"] == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("translation,diagnostic_status", [("memory", "ok"), (None, "unverified")])
async def test_pubmed_normal_zero_is_not_query_loss_or_provider_failure(translation, diagnostic_status):
    data = {"esearchresult": {"idlist": [], "count": "0"}}
    if translation is not None:
        data["esearchresult"]["querytranslation"] = translation
    fetcher = FakeFetcher(lambda _: data)
    result = await PubMedProvider(fetcher).search("memory")
    assert result["results"] == [] and result["warnings"] == [] and "errors" not in result
    assert result["query_diagnostics"]["status"] == diagnostic_status
    assert result["query_diagnostics"]["followup_skipped"] is False
    assert len(fetcher.calls) == 1


@pytest.mark.asyncio
async def test_pubmed_informational_warning_does_not_skip_candidates():
    data = {"idlist": ["12345"], "count": "1", "querytranslation": '"memory"[All Fields]',
            "warninglist": {"quotedphrasesnotfound": ["memory"]}}
    provider = PubMedProvider(None)

    async def api(*_):
        return json.dumps({"esearchresult": data}).encode()

    async def records(ids):
        assert ids == ["12345"]
        return pubmed._envelope("pubmed", [{"id": "pmid:12345"}])

    provider._api, provider._records = api, records
    result = await provider.search("memory")
    assert len(result["results"]) == 1
    assert result["query_diagnostics"] == {
        "status": "warning", "query_translation": '"memory"[All Fields]',
        "ignored_terms": [], "reason": "upstream_query_warning", "followup_skipped": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("data,code", [
    ({"esearchresult": {"idlist": [], "ERROR": "SECRET"}}, "upstream_error"),
    ({"error": "SECRET"}, "upstream_error"),
    ({"esearchresult": {"count": "0"}}, "invalid_result_shape"),
])
async def test_pubmed_upstream_failure_is_never_relabelled_as_zero_or_query_loss(data, code):
    with pytest.raises(PubMedProviderError) as caught:
        await PubMedProvider(FakeFetcher(lambda _: data)).search("memory")
    assert caught.value.code == code and "SECRET" not in str(caught.value)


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


@pytest.mark.asyncio
async def test_epmc_cited_by_count_and_journal_venue_are_mapped_for_ranking():
    response = epmc_response(
        epmc_item(citedByCount=1234, journalInfo={"journal": {"title": "Journal of memory"}}),
        epmc_item("54321", doi="10.1234/other", citedByCount=0),
        epmc_item("11111", doi="10.1234/bad", citedByCount="12"),
        epmc_item("22222", doi="10.1234/bool", citedByCount=True),
        epmc_item("33333", doi="10.1234/neg", citedByCount=-4),
    )
    result = await EuropePMCProvider(FakeFetcher(lambda _: response)).search("memory")
    first, zero, text, boolean, negative = result["results"]
    assert first["cited_by"] == 1234 and first["venue"] == "Journal of memory"
    assert zero["cited_by"] == 0
    for record in (text, boolean, negative):
        assert "cited_by" not in record  # unknown is not zero
    assert "venue" not in text


def _gate(cooldown=60.0, clock=None):
    return pubmed._RequestGate(0.0, cooldown=cooldown, clock=clock or FakeClock())


async def _request_once(fetcher, gate, provider="europepmc"):
    return await pubmed._request(fetcher, "https://example.test/x", "https://example.test/", provider, gate)


class HangingThenFailing:
    """First fetch waits until released, then fails; later fetches succeed."""

    def __init__(self):
        self.release = asyncio.Event()
        self.calls = 0

    async def fetch(self, url, **kwargs):
        self.calls += 1
        if self.calls == 1:
            await self.release.wait()
            raise CrawlerNetworkError("https://secret.example/?api_key=SECRET")
        return SimpleNamespace(content=b"{}", status_code=200)


@pytest.mark.asyncio
async def test_request_queued_behind_failing_one_fails_fast_with_cooling_down():
    gate = _gate()
    fetcher = HangingThenFailing()
    first = asyncio.create_task(_request_once(fetcher, gate))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(_request_once(fetcher, gate))
    await asyncio.sleep(0.05)  # second is now queued behind the in-flight first
    started = time.monotonic()
    fetcher.release.set()
    with pytest.raises(PubMedProviderError) as first_error:
        await first
    with pytest.raises(PubMedProviderError) as second_error:
        await second
    assert time.monotonic() - started < 0.5
    assert first_error.value.code == "network_error"
    assert second_error.value.code == "cooling_down"
    assert second_error.value.retryable is True
    assert second_error.value.as_dict()["retry_after_seconds"] == 60
    assert fetcher.calls == 1
    assert "SECRET" not in str(second_error.value) and "SECRET" not in str(first_error.value)


@pytest.mark.asyncio
async def test_cooldown_refuses_before_waiting_for_a_busy_gate():
    gate = _gate()
    gate.start_cooldown()
    fetcher = FakeFetcher(lambda _: pytest.fail("must not fetch"))
    assert gate.lock.acquire(blocking=False)  # another request holds the gate
    try:
        with pytest.raises(PubMedProviderError) as caught:
            await asyncio.wait_for(_request_once(fetcher, gate), timeout=1)
    finally:
        gate.lock.release()
    assert caught.value.code == "cooling_down"
    assert fetcher.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,seconds", [("europepmc", 60), ("pubmed", 30)])
async def test_cooldown_expires_with_clock_and_requests_flow_again(provider, seconds):
    clock = FakeClock()
    clock.now = 100.002
    gate = _gate(seconds, clock)
    failing = FakeFetcher(lambda _: CrawlerNetworkError("down"))
    with pytest.raises(PubMedProviderError, match="network_error"):
        await _request_once(failing, gate, provider)
    assert gate.cooldown_remaining() == seconds
    clock.now += seconds - 0.8
    with pytest.raises(PubMedProviderError) as caught:
        await _request_once(failing, gate, provider)
    assert caught.value.code == "cooling_down"
    assert caught.value.retry_after_seconds == 1  # rounded up, never zero while cooling
    assert len(failing.calls) == 1
    clock.now += 1.0
    working = FakeFetcher(lambda _: {"ok": True})
    assert json.loads(await _request_once(working, gate, provider)) == {"ok": True}
    assert len(working.calls) == 1


class StatusFetcher:
    def __init__(self, status):
        self.status = status
        self.calls = 0

    async def fetch(self, url, **kwargs):
        self.calls += 1
        return SimpleNamespace(content=b"{}", status_code=self.status)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_http_failures_that_signal_unhealthy_upstream_start_cooldown(status):
    gate = _gate()
    with pytest.raises(PubMedProviderError) as first:
        await _request_once(StatusFetcher(status), gate)
    assert first.value.code in {"rate_limited", "upstream_unavailable"}
    with pytest.raises(PubMedProviderError) as second:
        await _request_once(StatusFetcher(200), gate)
    assert second.value.code == "cooling_down"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 404])
async def test_request_rejected_does_not_start_cooldown(status):
    gate = _gate()
    with pytest.raises(PubMedProviderError) as first:
        await _request_once(StatusFetcher(status), gate)
    assert first.value.code == "request_rejected"
    ok = FakeFetcher(lambda _: {"ok": True})
    await _request_once(ok, gate)
    assert len(ok.calls) == 1 and gate.cooldown_remaining() == 0


@pytest.mark.asyncio
async def test_ncbi_and_europepmc_cooldowns_are_independent():
    ncbi, epmc = _gate(30.0), _gate(60.0)
    with pytest.raises(PubMedProviderError, match="network_error"):
        await _request_once(FakeFetcher(lambda _: CrawlerNetworkError("down")), epmc)
    assert epmc.cooldown_remaining() == 60.0 and ncbi.cooldown_remaining() == 0.0
    ok = FakeFetcher(lambda _: {"ok": True})
    await _request_once(ok, ncbi, "pubmed")
    assert len(ok.calls) == 1
    with pytest.raises(PubMedProviderError, match="network_error"):
        await _request_once(FakeFetcher(lambda _: CrawlerNetworkError("down")), ncbi, "pubmed")
    assert ncbi.cooldown_remaining() == 30.0  # NCBI uses its own, shorter window


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [None, 100.002])
async def test_pubmed_resolution_skips_epmc_enrichment_while_cooling_down(monkeypatch, start):
    if start is not None:
        monkeypatch.setattr(pubmed._EPMC_GATE, "clock", lambda: start)

    def handler(url):
        if "efetch.fcgi" in url:
            return pubmed_xml()
        return CrawlerNetworkError("https://secret.example/?api_key=SECRET")

    fetcher = FakeFetcher(handler)
    provider = PubMedProvider(fetcher)
    first = await provider.resolve("pmid:12345")
    assert first["errors"][0]["code"] == "network_error"
    second = await provider.resolve("pmid:12345")
    assert len(second["results"]) == 1  # metadata survives
    assert second["errors"][0]["code"] == "cooling_down"
    retry_after = second["errors"][0]["retry_after_seconds"]
    assert isinstance(retry_after, int) and 1 <= retry_after <= 60
    if start is not None:
        assert pubmed._EPMC_GATE.cooldown_remaining() == retry_after == 60
    assert any("europepmc: cooling_down" in warning for warning in second["warnings"])
    epmc_calls = [url for url, _ in fetcher.calls if "europepmc" in url]
    assert len(epmc_calls) == 1
    assert len([url for url, _ in fetcher.calls if "efetch.fcgi" in url]) == 2
    assert "SECRET" not in json.dumps(second)

