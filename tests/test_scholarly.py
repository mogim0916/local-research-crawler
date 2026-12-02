"""Provider-independent behavior: identity, provenance, routing and partial failure."""

import asyncio
import copy
from types import SimpleNamespace

import pytest

from local_crawler.scholarly import ScholarlySearch, canonical_doi, normalize_identifier


def paper(title="A study", *, doi=None, ids=None, year=2024, oa=None, locations=None):
    identifiers = dict(ids or {})
    if doi:
        identifiers["doi"] = doi
    return {"id": doi or str(identifiers), "title": title, "authors": ["A Researcher"],
            "abstract": "An abstract, not full text.", "year": year, "doi": doi,
            "identifiers": identifiers, "landing_url": "https://example.org/paper",
            "fulltext_urls": locations or [], "open_access": oa}


def arxiv(identifier="1706.03762v1", *, related_doi=None, pdf=True):
    return {"id": identifier, "title": "A preprint", "authors": ["Author"],
            "published_at": "2017-06-12T00:00:00Z", "abstract": "Abstract.",
            "doi": related_doi, "abstract_url": f"https://arxiv.org/abs/{identifier}",
            "pdf_url": f"https://arxiv.org/pdf/{identifier}" if pdf else None}


class Provider:
    def __init__(self, records=(), *, error=None, delay=0, status=None):
        self.records = list(records)
        self.error = error
        self.delay = delay
        self.status = status
        self.calls = []

    async def search(self, query, **options):
        self.calls.append(("search", query, options))
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return {"results": copy.deepcopy(self.records), "warnings": [], "status": self.status}

    async def resolve(self, identifier):
        self.calls.append(("resolve", identifier, {}))
        if self.error:
            raise self.error
        return {"results": copy.deepcopy(self.records), "warnings": [], "status": self.status}


def engine(providers, **settings):
    return ScholarlySearch(None, SimpleNamespace(**settings), providers=providers)


def test_doi_normalization_preserves_punctuation_unicode_and_raw_percent():
    assert canonical_doi(" DOI:10.1234/ABC(foo)/ ") == "10.1234/abc(foo)/"
    assert canonical_doi("https://doi.org/10.1234/ABC%28foo%29?utm_source=x") == "10.1234/abc(foo)"
    assert canonical_doi("10.1234/A%2FB") == "10.1234/a%2fb"
    assert canonical_doi("10.1234/ÄΣABC") == "10.1234/ÄΣabc"
    assert canonical_doi("10.18653/v1/N19-1423") == "10.18653/v1/n19-1423"


@pytest.mark.parametrize(("raw", "expected"), [
    ("https://arxiv.org/pdf/1706.03762v7.pdf#page=3", "arxiv:1706.03762v7"),
    ("https://arxiv.org/abs/math.GT/0309136", "arxiv:math.GT/0309136"),
    ("12345", "pmid:12345"), ("PMID:12345", "pmid:12345"),
    ("PMC12345", "pmcid:PMC12345"),
    ("https://pmc.ncbi.nlm.nih.gov/articles/PMC12345/", "pmcid:PMC12345"),
    ("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC12345/", "pmcid:PMC12345"),
    ("https://pubmed.ncbi.nlm.nih.gov/12345/", "pmid:12345"),
    ("https://europepmc.org/article/MED/12345", "pmid:12345"),
    ("https://openalex.org/W12345", "openalex:W12345"),
])
def test_known_identifier_urls(raw, expected):
    assert normalize_identifier(raw) == expected


@pytest.mark.parametrize("raw", [
    "https://arxiv.org.evil/abs/1706.03762", "https://doi.org@evil.org/10.1234/x",
    "https://doi.org:8443/10.1234/x", "https://doi.org/10.1234/x%QQ",
    "https://publisher.example/paper/12345", "https://arxiv.org/abs/../1706.03762",
    "doi:bad", "PMID:PMC123", "file:///secret", "arxiv:1706.03762v0",
])
def test_unrecognized_identifier_rejected(raw):
    with pytest.raises(ValueError):
        normalize_identifier(raw)


@pytest.mark.asyncio
async def test_round_robin_order_independent_of_completion_and_preserves_provenance():
    providers = {
        "crossref": Provider([paper("A1", doi="10.1234/a1"), paper("A2", doi="10.1234/a2")], delay=.02),
        "pubmed": Provider([paper("B1", ids={"pmid": "1"}), paper("B2", ids={"pmid": "2"})]),
    }
    result = await engine(providers).search("attention", sources=["crossref", "pubmed"], limit=4)
    assert [r["title"] for r in result["results"]] == ["A1", "B1", "A2", "B2"]
    assert result["results"][0]["provenance"][0]["source_engine"] == "crossref"
    assert all(s["attempted"] for s in result["sources"])
    assert all(s["status"] == "ok" for s in result["sources"])


@pytest.mark.asyncio
async def test_compatible_bridge_merges_records_and_evidence():
    providers = {
        "crossref": Provider([paper("Primary", doi="10.1234/X")]),
        "pubmed": Provider([paper("Same work", ids={"pmid": "1"})]),
        "europepmc": Provider([paper("Bridge", doi="https://doi.org/10.1234/x", ids={"pmid": "1"})]),
    }
    result = await engine(providers).search("x", sources=list(providers))
    assert len(result["results"]) == 1
    record = result["results"][0]
    assert record["title"] == "Primary"
    assert record["identifiers"] == {"doi": "10.1234/x", "pmid": "1"}
    assert record["sources"] == list(providers)
    assert len(record["provenance"]) == 3
    assert result["deduplicated_count"] == 2


@pytest.mark.asyncio
async def test_merge_preserves_disagreeing_provider_claims_and_keeps_correction_notice():
    primary = paper("Primary", doi="10.1234/topic")
    openalex_claim = {"provider": "openalex", "record_id": "https://openalex.org/W123",
                      "field": "is_retracted", "value": False, "is_retracted": False}
    pubmed_claim = {"provider": "pubmed", "record_id": "pmid:10",
                    "field": "PublicationType", "value": "Retracted Publication", "is_retracted": True}
    relation = {"provider": "pubmed", "type": "RetractionIn",
                "source_identifiers": {"pmid": "10"}, "target_identifiers": {"pmid": "11"}}
    correction = paper("Erratum", doi="10.1234/erratum")
    correction["publication_status_claims"] = [
        {"provider": "pubmed", "publication_role": "correction_notice", "value": "Published Erratum"},
    ]
    providers = {
        "crossref": Provider([primary]),
        "openalex": Provider([primary | {"publication_status_claims": [openalex_claim]}]),
        "pubmed": Provider([primary | {"publication_status_claims": [pubmed_claim],
                                       "publication_update_relations": [relation]}, correction]),
    }

    result = await engine(providers).search("topic", sources=list(providers))

    merged, notice = result["results"]
    assert merged["publication_status_claims"] == [openalex_claim, pubmed_claim]
    assert merged["publication_update_relations"] == [relation]
    assert merged["sources"] == list(providers)
    assert notice["doi"] == "10.1234/erratum"
    assert result["excluded_component_count"] == 0


@pytest.mark.asyncio
async def test_conflicting_bridge_does_not_merge_through_ambiguous_pmid():
    providers = {
        "crossref": Provider([paper(doi="10.1234/x", ids={"pmid": "1"})]),
        "pubmed": Provider([paper(doi="10.1234/y", ids={"pmid": "1"})]),
        "europepmc": Provider([paper(ids={"pmid": "1"})]),
    }
    result = await engine(providers).search("x", sources=list(providers))
    assert len(result["results"]) == 3
    assert any("conflicting" in warning for warning in result["warnings"])


@pytest.mark.asyncio
async def test_titles_and_numeric_identifiers_in_different_namespaces_do_not_merge():
    providers = {
        "crossref": Provider([paper("Identical title", doi="10.1234/a")]),
        "pubmed": Provider([paper("Identical title", ids={"pmid": "42"})]),
        "europepmc": Provider([paper("Identical title", ids={"pmcid": "PMC42"})]),
    }
    result = await engine(providers).search("x", sources=list(providers))
    assert len(result["results"]) == 3


@pytest.mark.asyncio
async def test_arxiv_versions_merge_with_exact_version_links_preserved():
    providers = {"arxiv": Provider([arxiv("1706.03762v1"), arxiv("1706.03762v7")])}
    result = await engine(providers).search("x", sources=["arxiv"])
    record = result["results"][0]
    assert len(result["results"]) == 1
    assert record["identifier_aliases"]["arxiv"] == ["1706.03762v1", "1706.03762v7"]
    assert len(record["fulltext_urls"]) == 2
    assert record["doi"] == "10.48550/arxiv.1706.03762"


@pytest.mark.asyncio
async def test_arxiv_external_journal_doi_is_related_not_identity():
    journal = "10.21105/joss.00861"
    providers = {"arxiv": Provider([arxiv("1802.03426v1", related_doi=journal)]),
                 "crossref": Provider([paper("UMAP", doi=journal)])}
    result = await engine(providers).search("UMAP", sources=list(providers))
    assert len(result["results"]) == 2
    preprint = result["results"][0]
    assert preprint["related_dois"] == [journal]
    assert preprint["reported_doi"] == journal
    assert preprint["doi"] == "10.48550/arxiv.1802.03426"


@pytest.mark.asyncio
async def test_evidenced_openalex_alias_can_merge_and_resolve_without_overwriting_primary():
    requested = "10.48550/arxiv.1706.03762"
    oa = paper("Published version", doi="10.1234/journal", ids={"openalex": "W123"})
    oa["identifier_aliases"] = {"doi": ["10.1234/journal", requested]}
    providers = {"openalex": Provider([oa]), "arxiv": Provider([arxiv()])}
    result = await engine(providers).search("x", sources=list(providers))
    assert len(result["results"]) == 1
    assert result["results"][0]["doi"] == "10.1234/journal"
    assert set(result["results"][0]["identifier_aliases"]["doi"]) == {requested, "10.1234/journal"}
    resolved = await engine(providers).resolve("doi:" + requested, sources=["openalex"])
    assert len(resolved["results"]) == 1
    assert resolved["results"][0]["matched_identifier"] == "doi:" + requested


@pytest.mark.asyncio
async def test_partial_failure_keeps_success_and_redacts_credentials():
    key = "super-secret-api-key"
    providers = {"crossref": Provider([paper(doi="10.1234/x")]),
                 "openalex": Provider(error=RuntimeError(f"request ?api_key={key} failed"))}
    result = await engine(providers, openalex_api_key=key).search("x", sources=list(providers))
    assert len(result["results"]) == 1
    assert result["status"] == "partial"
    assert result["sources"][1]["status"] == "error"
    assert result["sources"][1]["configured"] is True
    assert key not in str(result)


@pytest.mark.asyncio
async def test_enrichment_failure_preserves_structured_status_and_metadata():
    class PartialProvider:
        async def search(self, query, **kwargs):
            return {"results": [paper(ids={"pmid": "123"})],
                    "warnings": ["OA verification unavailable"],
                    "errors": [{"provider": "europepmc", "code": "timeout", "retryable": True}]}

    result = await engine({"pubmed": PartialProvider()}).search("x", sources=["pubmed"])
    assert len(result["results"]) == 1
    assert result["status"] == "partial"
    assert result["sources"][0]["errors"][0]["code"] == "timeout"


@pytest.mark.asyncio
async def test_anonymous_openalex_is_attempted_and_real_unconfigured_response_visible():
    p = Provider([paper(doi="10.1234/x")])
    result = await engine({"openalex": p}).search("x", sources=["openalex"])
    assert p.calls
    assert result["sources"][0]["auth_mode"] == "anonymous"
    assert result["sources"][0]["configured"] is False
    unavailable = await engine({"openalex": Provider(status="unconfigured")}).search(
        "x", sources=["openalex"])
    assert unavailable["sources"][0]["status"] == "unconfigured"


@pytest.mark.asyncio
async def test_unknown_year_and_oa_evidence_are_not_assumed():
    p = Provider([
        paper("Unknown year", doi="10.1234/1", year=None, oa=True),
        paper("PDF is not OA evidence", doi="10.1234/2", year=2024,
              locations=[{"url": "https://example.org/paper.pdf", "format": "pdf"}]),
        paper("Valid", doi="10.1234/3", year=2024, oa=True),
    ])
    result = await engine({"crossref": p}).search("x", sources=["crossref"],
                                                  year_from=2020, open_access_only=True)
    assert [r["title"] for r in result["results"]] == ["Valid"]
    assert result["filtered_count"] == 2


@pytest.mark.asyncio
async def test_arxiv_missing_pdf_is_not_open_access_evidence():
    result = await engine({"arxiv": Provider([arxiv(pdf=False)])}).search(
        "x", sources=["arxiv"], open_access_only=True)
    assert result["results"] == []


@pytest.mark.asyncio
async def test_routing_is_explicit_and_never_inferred_from_query_keywords():
    names = ["arxiv", "crossref", "pubmed", "europepmc", "openalex"]
    p = {name: Provider() for name in names}
    search = engine(p)
    broad = await search.search("cancer physics education")
    assert broad["routing"]["selected_sources"] == ["crossref", "openalex", "europepmc", "arxiv"]
    assert broad["routing"]["keyword_inference"] is False
    biomedical = await search.search("example", discipline="medicine")
    assert biomedical["routing"]["selected_sources"][:2] == ["pubmed", "europepmc"]
    explicit = await search.search("example", sources=["crossref", "crossref", "arxiv"], discipline="medicine")
    assert explicit["routing"]["selected_sources"] == ["crossref", "arxiv"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("discipline", "canonical"), [
    ("writing_language", "writing_language"),
    ("writing_and_language", "writing_language"),
    ("writing_language_literature", "writing_language"),
    ("mathematics_and_statistics", "mathematics"),
    ("psychology_and_cognitive_science", "psychology"),
    ("computer_science_and_ai", "computer_science"),
    ("social_sciences_and_economics", "social_sciences"),
])
async def test_corpus_disciplines_and_explicit_config_aliases(discipline, canonical):
    result = await engine({"crossref": Provider()}).search(
        "academic writing", sources=["crossref"], discipline=discipline)
    assert result["routing"]["discipline"] == canonical
    assert result["routing"]["requested_discipline"] == discipline


@pytest.mark.asyncio
async def test_components_excluded_from_search_but_flagged_and_kept_in_exact_resolve():
    component = paper("Table 4: experiments", doi="10.7717/peerj.4115/table-4")
    component["work_type"] = "component"
    legitimate = paper("Table representations in learning", doi="10.1234/article")
    legitimate["work_type"] = "journal-article"
    chapter = paper("A chapter on figures", doi="10.1234/chapter")
    chapter["work_type"] = "book-chapter"
    p = Provider([component, legitimate, chapter])
    result = await engine({"crossref": p}).search("experiments", sources=["crossref"])
    assert [r["doi"] for r in result["results"]] == ["10.1234/article", "10.1234/chapter"]
    assert result["excluded_component_count"] == 1
    assert result["filtered_count"] == 1
    assert result["excluded_components"][0]["doi"] == "10.7717/peerj.4115/table-4"
    assert any("component/table/figure" in warning for warning in result["warnings"])
    resolved = await engine({"crossref": p}).resolve(component["doi"], sources=["crossref"])
    assert resolved["results"][0]["is_component"] is True
    assert resolved["results"][0]["work_type"] == "component"
    assert resolved["excluded_component_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("work_type", ["figure", "table", "supplementary-materials", "paratext"])
async def test_explicit_openalex_component_types_are_excluded(work_type):
    record = paper(doi="10.1234/component")
    record["work_type"] = work_type
    result = await engine({"openalex": Provider([record])}).search("x", sources=["openalex"])
    assert result["results"] == []
    assert result["excluded_component_count"] == 1


@pytest.mark.asyncio
async def test_reported_other_version_annotation_has_evidence_but_no_merge():
    doi = "10.1093/imaiai/iaae032"
    preprint = arxiv("2303.02150v4", related_doi=doi)
    preprint.update(title="Concentration for Markov Dependent Models",
                    authors=["Joe Neeman", "Bobby Shi", "Rachel Ward"])
    journal = paper("Concentration for Markov-dependent Models", doi=doi)
    journal["authors"] = list(preprint["authors"])
    result = await engine({"arxiv": Provider([preprint]), "crossref": Provider([journal])}).search(
        "concentration", sources=["arxiv", "crossref"])
    assert len(result["results"]) == 2
    assert result["deduplicated_count"] == 0
    assert result["related_work_candidate_count"] == 1
    pair = result["related_work_pairs"][0]
    assert pair["relation"] == "reported_other_version_candidate"
    assert pair["evidence"]["reported_doi_matches"] == [doi]
    assert pair["merged"] is False
    assert result["results"][0]["related_work"][0]["target_rank"] == 2


@pytest.mark.asyncio
async def test_exact_metadata_without_explicit_doi_is_only_overlap_candidate():
    title = "Conditional calibration for false discovery rate control under dependence"
    preprint = arxiv("2007.10438v1")
    preprint.update(title=title, authors=["William Fithian", "Lihua Lei"])
    journal = paper(title, doi="10.1214/21-aos2137")
    journal["authors"] = list(preprint["authors"])
    result = await engine({"arxiv": Provider([preprint]), "crossref": Provider([journal])}).search(
        "conditional calibration", sources=["arxiv", "crossref"])
    assert len(result["results"]) == 2
    pair = result["related_work_pairs"][0]
    assert pair["relation"] == "metadata_overlap_candidate"
    assert pair["evidence"]["reported_doi_matches"] == []
    assert "no explicit version link" in pair["note"]


@pytest.mark.asyncio
async def test_related_work_requires_complete_author_agreement_and_exact_title():
    doi = "10.21105/joss.00861"
    preprint = arxiv("1802.03426v1", related_doi=doi)
    preprint.update(title="UMAP", authors=["Leland McInnes", "John Healy", "James Melville"])
    journal = paper("UMAP", doi=doi)
    journal["authors"] = ["Leland McInnes", "John Healy", "Nathaniel Saul", "Lukas Großberger"]
    p = Provider([journal])
    search = engine({"arxiv": Provider([preprint]), "crossref": p})
    result = await search.search("UMAP", sources=["arxiv", "crossref"])
    assert result["related_work_candidate_count"] == 0
    journal["authors"] = list(preprint["authors"])
    journal["authors_truncated"] = True
    p.records = [journal]
    truncated = await search.search("UMAP", sources=["arxiv", "crossref"])
    assert truncated["related_work_candidate_count"] == 0
    journal["authors_truncated"] = False
    journal["title"] = "UMAP revisited"
    p.records = [journal]
    fuzzy = await search.search("UMAP", sources=["arxiv", "crossref"])
    assert fuzzy["related_work_candidate_count"] == 0


@pytest.mark.asyncio
async def test_resolve_exact_identifier_excludes_wrong_provider_result():
    p = Provider([paper(doi="10.1234/wrong")])
    result = await engine({"crossref": p}).resolve("10.1234/requested", sources=["crossref"])
    assert result["results"] == []
    assert result["sources"][0]["accepted_count"] == 0
    assert result["warnings"]


@pytest.mark.asyncio
async def test_resolve_canonical_arxiv_doi_but_not_invented_versioned_doi():
    p = Provider([arxiv("1412.6980v9")])
    search = engine({"arxiv": p})
    resolved = await search.resolve("https://doi.org/10.48550/arXiv.1412.6980", sources=["arxiv"])
    assert p.calls[-1][1] == "arxiv:1412.6980"
    assert resolved["normalized_identifier"] == "doi:10.48550/arxiv.1412.6980"
    assert resolved["results"][0]["identifiers"]["arxiv"] == "1412.6980v9"
    before = len(p.calls)
    invalid = await search.resolve("10.48550/arXiv.1412.6980v1", sources=["arxiv"])
    assert invalid["results"] == []
    assert invalid["sources"][0]["attempted"] is False
    assert len(p.calls) == before


@pytest.mark.asyncio
async def test_explicit_arxiv_version_not_replaced_by_latest():
    p = Provider([arxiv("1706.03762v7")])
    result = await engine({"arxiv": p}).resolve("arxiv:1706.03762v1")
    assert result["results"] == []


@pytest.mark.asyncio
async def test_unknown_publisher_url_never_fetches_and_provider_miss_not_invalid_doi():
    providers = {"crossref": Provider(), "openalex": Provider([paper(doi="10.1234/x")])}
    search = engine(providers)
    unknown = await search.resolve("https://publisher.example/1234")
    assert unknown["status"] == "unsupported"
    assert all(not p.calls for p in providers.values())
    found = await search.resolve("10.1234/x", sources=list(providers))
    assert len(found["results"]) == 1
    assert found["sources"][0]["status"] == "empty"


@pytest.mark.asyncio
async def test_limits_validate_before_provider_calls_and_output_is_bounded():
    p = Provider([paper(str(i), doi=f"10.1234/{i}") for i in range(100)])
    search = engine({"crossref": p})
    for kwargs in ({"limit": True}, {"limit": 51}, {"year_from": 2025, "year_to": 2020},
                   {"sources": "crossref"}, {"sources": ["unknown"]}, {"open_access_only": "yes"}):
        with pytest.raises(ValueError):
            await search.search("x", **kwargs)
    assert not p.calls
    result = await search.search("x", sources=["crossref"], limit=3)
    assert len(result["results"]) == 3
    assert result["candidate_count"] == 20
    assert p.calls[0][2]["limit"] == 3
