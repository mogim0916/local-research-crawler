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
    def __init__(self, records=(), *, error=None, delay=0, status=None, warnings=(), info_warnings=()):
        self.records = list(records)
        self.error = error
        self.delay = delay
        self.status = status
        self.warnings = list(warnings)
        self.info_warnings = list(info_warnings)
        self.calls = []

    async def search(self, query, **options):
        self.calls.append(("search", query, options))
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        envelope = {"results": copy.deepcopy(self.records),
                    "warnings": [*self.warnings, *self.info_warnings], "status": self.status}
        if self.info_warnings:
            envelope["info_warnings"] = list(self.info_warnings)
        return envelope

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
async def test_records_in_different_namespaces_merge_only_with_matching_title_author_and_year():
    providers = {
        "crossref": Provider([paper("Identical title", doi="10.1234/a")]),
        "pubmed": Provider([paper("Identical title", ids={"pmid": "42"})]),
        "europepmc": Provider([paper("Identical title", ids={"pmcid": "PMC42"})]),
    }
    result = await engine(providers).search("x", sources=list(providers))
    assert len(result["results"]) == 1
    assert result["results"][0]["identifiers"] == {"doi": "10.1234/a", "pmid": "42", "pmcid": "PMC42"}
    other_author = paper("Identical title", ids={"pmid": "42"})
    other_author["authors"] = ["B Someone"]
    split = await engine({"crossref": Provider([paper("Identical title", doi="10.1234/a")]),
                          "pubmed": Provider([other_author])}).search("x", sources=["crossref", "pubmed"])
    assert len(split["results"]) == 2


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
    preprint = next(r for r in result["results"] if r["source_engine"] == "arxiv")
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


ALL_NAMES = ("arxiv", "crossref", "pubmed", "europepmc", "openalex", "semanticscholar", "eric", "kci")


def all_providers():
    return {name: Provider() for name in ALL_NAMES}


@pytest.mark.asyncio
async def test_default_routing_is_broad_and_explicit_sources_always_win():
    search = engine(all_providers())
    broad = await search.search("moral reasoning development")
    assert broad["routing"]["selected_sources"] == ["crossref", "openalex", "semanticscholar"]
    assert broad["routing"]["keyword_inference"] is False
    assert "Semantic Scholar" in broad["routing"]["reason"]
    biomedical = await search.search("example", discipline="medicine")
    assert biomedical["routing"]["selected_sources"][:2] == ["pubmed", "europepmc"]
    assert "arxiv" not in biomedical["routing"]["selected_sources"]
    explicit = await search.search("example", sources=["crossref", "crossref", "arxiv"], discipline="medicine")
    assert explicit["routing"]["selected_sources"] == ["crossref", "arxiv"]
    assert explicit["routing"]["reason"] == "Explicit source order supplied by caller."
    explicit_ko = await search.search("한국어 질의", sources=["openalex", "arxiv"], discipline="education")
    assert explicit_ko["routing"]["selected_sources"] == ["openalex", "arxiv"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("discipline", "expected"), [
    ("psychology", ["crossref", "openalex", "semanticscholar", "europepmc", "pubmed"]),
    ("psychology_and_cognitive_science", ["crossref", "openalex", "semanticscholar", "europepmc", "pubmed"]),
    ("education", ["crossref", "openalex", "semanticscholar", "eric"]),
    ("philosophy", ["crossref", "openalex", "semanticscholar"]),
    ("computer_science", ["arxiv", "crossref", "openalex", "semanticscholar"]),
    ("mathematics_and_statistics", ["arxiv", "crossref", "openalex", "semanticscholar"]),
    ("statistics", ["arxiv", "crossref", "openalex", "semanticscholar"]),
    ("physics", ["arxiv", "crossref", "openalex", "semanticscholar"]),
    ("chemistry", ["crossref", "openalex", "semanticscholar", "europepmc"]),
    ("medicine", ["pubmed", "europepmc", "crossref", "openalex", "semanticscholar"]),
])
async def test_discipline_routing_adds_sources_with_reason(discipline, expected):
    result = await engine(all_providers()).search("example", discipline=discipline)
    assert result["routing"]["selected_sources"] == expected
    called = {s["source"] for s in result["sources"] if s["attempted"]}
    assert called == set(expected)
    assert result["routing"]["reason"]


@pytest.mark.asyncio
async def test_clinical_terms_add_biomedical_indexes_and_say_so():
    search = engine(all_providers())
    result = await search.search("randomized trial of vaccine in patients")
    routing = result["routing"]
    assert routing["selected_sources"] == ["crossref", "openalex", "semanticscholar", "europepmc", "pubmed"]
    assert routing["keyword_inference"] is True
    assert "Clinical terms" in routing["reason"] and "patients" in routing["reason"]
    plain = await search.search("cell phone use in classrooms")
    # "cell" is on the list: the reason names it, so the signal is never hidden
    assert "cell" in plain["routing"]["reason"]
    unrelated = await search.search("moral reasoning in adolescence")
    assert "europepmc" not in unrelated["routing"]["selected_sources"]


@pytest.mark.asyncio
async def test_hangul_query_adds_kci_first_drops_arxiv_semanticscholar_and_eric():
    providers = all_providers()
    search = engine(providers, kci_api_key="kci-test-key")
    result = await search.search("작업기억 훈련 전이 효과", discipline="computer_science")
    routing = result["routing"]
    assert routing["selected_sources"] == ["kci", "crossref", "openalex"]
    assert routing["language_signal"] == "hangul"
    assert "arxiv, semanticscholar dropped" in routing["reason"] and "KCI first" in routing["reason"]
    assert not providers["arxiv"].calls and not providers["semanticscholar"].calls
    assert providers["kci"].calls
    kci = next(s for s in result["sources"] if s["source"] == "kci")
    assert kci["configured"] is True and kci["auth_mode"] == "api_key"
    education = await search.search("대학 교육과정 평가", discipline="education")
    assert education["routing"]["selected_sources"] == ["kci", "crossref", "openalex"]
    assert "semanticscholar, eric dropped" in education["routing"]["reason"]
    assert not providers["eric"].calls
    mixed = await search.search("transfer 효과")
    assert mixed["routing"]["selected_sources"] == ["kci", "crossref", "openalex"]
    assert "semanticscholar dropped" in mixed["routing"]["reason"]


@pytest.mark.asyncio
async def test_hangul_query_keeps_biomedical_indexes_only_when_explicitly_added_and_explicit_sources_win():
    providers = all_providers()
    search = engine(providers, kci_api_key="kci-test-key")
    medicine = await search.search("당뇨 치료 효과", discipline="medicine")
    assert medicine["routing"]["selected_sources"] == ["kci", "pubmed", "europepmc", "crossref", "openalex"]
    psychology = await search.search("작업기억 훈련", discipline="psychology")
    assert psychology["routing"]["selected_sources"] == ["kci", "crossref", "openalex", "europepmc", "pubmed"]
    clinical = await search.search("환자 clinical trial 결과")
    assert clinical["routing"]["selected_sources"] == ["kci", "crossref", "openalex", "europepmc", "pubmed"]
    assert clinical["routing"]["keyword_inference"] is True
    plain = await search.search("작업기억 훈련")
    assert "europepmc" not in plain["routing"]["selected_sources"]
    explicit = await search.search("작업기억 훈련", sources=["semanticscholar", "eric"])
    assert explicit["routing"]["selected_sources"] == ["semanticscholar", "eric"]
    assert explicit["routing"]["language_signal"] is None


@pytest.mark.asyncio
async def test_unconfigured_kci_is_reported_with_its_hint_and_makes_no_request():
    from local_crawler.providers.kci import KciProvider

    class Fetcher:
        calls = 0

        async def fetch(self, *args, **kwargs):
            Fetcher.calls += 1
            raise AssertionError("no request expected")

    providers = {"kci": KciProvider(Fetcher()),
                 "crossref": Provider([paper("작업기억 훈련", doi="10.1234/ko")]),
                 "openalex": Provider()}
    result = await engine(providers).search("작업기억 훈련")
    kci = next(s for s in result["sources"] if s["source"] == "kci")
    assert kci["status"] == "unconfigured" and kci["configured"] is False
    assert kci["auth_mode"] == "unconfigured"
    assert "KCI_API_KEY" in kci["error"] or "KCI_API_KEY" in str(kci.get("errors"))
    assert Fetcher.calls == 0
    assert result["status"] == "partial" and len(result["results"]) == 1
    assert "KCI_API_KEY" in result["routing"]["reason"] and "unconfigured" in result["routing"]["reason"]
    assert kci["attempted"] is False and "KCI_API_KEY" in kci["message"]
    compact = await engine(providers).search("작업기억 훈련", detail="compact")
    row = next(s for s in compact["sources"] if s["source"] == "kci")
    assert row["status"] == "unconfigured" and "KCI_API_KEY" in row["hint"]


@pytest.mark.asyncio
async def test_new_provider_records_participate_in_ranking_with_title_abstract_cited_by_and_venue():
    off_topic = work("Soil carbon turnover", doi="10.1/soil", cited=5000, abstract="Soil.")
    good = work("Mindset interventions and academic achievement", ids={"eric": "EJ1234567"}, year=2019,
                abstract="A growth mindset intervention raises achievement.", cited=300)
    good["venue"] = "Journal of Educational Psychology"
    s2 = work("Growth mindset and achievement: a meta-analysis", doi="10.2/s2", year=2018, cited=900,
              abstract="Meta-analysis of growth mindset interventions on academic achievement.")
    s2["venue"] = "Psychological Science"
    providers = {"crossref": Provider([off_topic]), "semanticscholar": Provider([s2]), "eric": Provider([good])}
    result = await engine(providers).search("growth mindset academic achievement",
                                            sources=list(providers), detail="compact")
    titles = [r["title"] for r in result["results"]]
    assert titles[-1] == "Soil carbon turnover"
    top = {r["title"]: r for r in result["results"]}
    assert top["Growth mindset and achievement: a meta-analysis"]["cited_by"] == 900
    assert top["Growth mindset and achievement: a meta-analysis"]["venue"] == "Psychological Science"
    assert top["Mindset interventions and academic achievement"]["venue"] == "Journal of Educational Psychology"


@pytest.mark.asyncio
async def test_new_provider_keys_are_scrubbed_from_errors_and_statuses_report_auth_mode():
    s2_key, kci_key = "s2-secret-token-123", "kci-secret-token-456"
    providers = {"semanticscholar": Provider(error=RuntimeError(f"failed x-api-key {s2_key} for {s2_key}")),
                 "kci": Provider(error=RuntimeError(f"https://x/?key={kci_key}&a=1 and {kci_key}")),
                 "eric": Provider([paper("Tutoring outcomes", doi="10.3/e")])}
    result = await engine(providers, semantic_scholar_api_key=s2_key, kci_api_key=kci_key).search(
        "x", sources=list(providers))
    assert s2_key not in str(result) and kci_key not in str(result)
    by = {s["source"]: s for s in result["sources"]}
    assert by["semanticscholar"]["configured"] is True and by["semanticscholar"]["auth_mode"] == "api_key"
    assert by["kci"]["configured"] is True
    assert "configured" not in by["eric"]


@pytest.mark.asyncio
async def test_provider_declared_auth_mode_is_reported():
    class Anonymous(Provider):
        auth_mode = "anonymous"

    result = await engine({"semanticscholar": Anonymous([paper(doi="10.4/x")]),
                           "eric": Anonymous([paper("E", doi="10.5/x")])}).search(
        "x", sources=["semanticscholar", "eric"])
    by = {s["source"]: s for s in result["sources"]}
    assert by["semanticscholar"]["auth_mode"] == "anonymous" and by["semanticscholar"]["configured"] is False
    assert by["eric"]["auth_mode"] == "anonymous"


def test_default_providers_register_new_sources_with_settings_keys():
    settings = SimpleNamespace(semantic_scholar_api_key="s2-key", kci_api_key="kci-key",
                               openalex_api_key="", scholarly_contact_email="")
    search = ScholarlySearch(None, settings)
    assert {"semanticscholar", "eric", "kci"} <= set(search.providers)
    assert search.providers["semanticscholar"].auth_mode == "api_key"
    assert search.providers["kci"].auth_mode == "api_key"
    assert ScholarlySearch(None, SimpleNamespace()).providers["kci"].auth_mode == "unconfigured"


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
    for kwargs in ({"limit": True}, {"limit": 51}, {"detail": "verbose"}, {"year_from": 2025, "year_to": 2020},
                   {"sources": "crossref"}, {"sources": ["unknown"]}, {"open_access_only": "yes"}):
        with pytest.raises(ValueError):
            await search.search("x", **kwargs)
    assert not p.calls
    result = await search.search("x", sources=["crossref"], limit=3)
    assert len(result["results"]) == 3
    assert result["candidate_count"] == 25
    assert p.calls[0][2]["limit"] == 25


# ------------------------------------------------- relevance ranking, versions and compact output

def work(title, *, doi=None, ids=None, year=2015, authors=("Ada Lovelace",), cited=None, kind=None,
         abstract="", locations=None, oa=None):
    record = paper(title, doi=doi, ids=ids, year=year, oa=oa, locations=locations)
    record["authors"] = list(authors)
    record["abstract"] = abstract
    if cited is not None:
        record["cited_by"] = cited
    if kind:
        record["work_type"] = kind
    return record


@pytest.mark.asyncio
async def test_on_topic_cited_classic_outranks_off_topic_arxiv_hit_and_routing_says_so():
    arxiv_hit = arxiv("2401.00001v1")
    arxiv_hit.update(title="Memory agents for reinforcement learning", abstract="Agents with external memory.")
    classic = work("Improving fluid intelligence with training on working memory", doi="10.1073/pnas.0801268105",
                   year=2008, cited=2694, authors=("Susanne Jaeggi",),
                   abstract="Working memory training transfers to fluid intelligence.")
    oa = Provider([work("Unrelated physics note", doi="10.1111/x", cited=5, authors=("B Other",)), classic])
    result = await engine({"arxiv": Provider([arxiv_hit]), "openalex": oa}).search(
        "working memory training transfer", sources=["arxiv", "openalex"], limit=3)
    titles = [r["title"] for r in result["results"]]
    assert titles[0] == "Improving fluid intelligence with training on working memory"
    assert titles[-1] == "Unrelated physics note" or titles.index("Memory agents for reinforcement learning") > 0
    assert "round robin" not in result["routing"]["ranking"]
    assert "citation" in result["routing"]["ranking"] and "term coverage" in result["routing"]["ranking"]
    assert "blended: relevance + influential works (on-topic only)" in result["routing"]["ranking"]
    assert all("_ranks" not in r and "_order" not in r and "_rank_group" not in r for r in result["results"])
    assert result["results"][0]["relevance_score"] > result["results"][-1]["relevance_score"]


@pytest.mark.asyncio
async def test_pool_size_is_larger_than_limit_and_openalex_alone_gets_classics():
    providers = {name: Provider() for name in ("crossref", "openalex", "europepmc", "arxiv", "pubmed")}
    search = engine(providers)
    await search.search("topic", sources=list(providers), limit=10)
    sizes = {name: p.calls[0][2]["limit"] for name, p in providers.items()}
    assert sizes == {"crossref": 30, "openalex": 30, "europepmc": 30, "arxiv": 30, "pubmed": 30}
    assert providers["openalex"].calls[0][2]["classics"] == 10
    assert all("classics" not in p.calls[0][2] for n, p in providers.items() if n != "openalex")
    await search.search("topic", sources=list(providers), limit=2)
    assert {p.calls[1][2]["limit"] for p in providers.values()} == {25}
    await search.search("topic", sources=list(providers), limit=50)
    assert {name: p.calls[2][2]["limit"] for name, p in providers.items()} == {
        "crossref": 100, "openalex": 100, "europepmc": 100, "arxiv": 30, "pubmed": 100}


@pytest.mark.asyncio
async def test_preprint_and_version_of_record_merge_keeping_vor_metadata_and_all_fulltext():
    green = {"url": "https://arxiv.org/pdf/1706.03762", "format": "pdf", "source": "arxiv", "access": "open"}
    preprint = work("Attention is all you need", doi="10.48550/arXiv.1706.03762", year=2017,
                    authors=("Ashish Vaswani", "Noam Shazeer"), locations=[green], oa=True)
    preprint["work_type"] = "posted-content"
    vor = work("Attention Is All You Need", doi="10.5555/3295222.3295349", year=2018, cited=100000,
               authors=("Vaswani, Ashish", "Shazeer, Noam"), abstract="The dominant sequence models.",
               locations=[{"url": "https://papers.example/vaswani.pdf", "format": "pdf", "source": "crossref",
                           "access": "unknown"}], kind="journal-article")
    result = await engine({"openalex": Provider([preprint]), "crossref": Provider([vor])}).search(
        "attention", sources=["openalex", "crossref"])
    assert len(result["results"]) == 1
    record = result["results"][0]
    assert record["doi"] == "10.5555/3295222.3295349" and record["year"] == 2018
    assert set(record["identifier_aliases"]["doi"]) == {"10.5555/3295222.3295349", "10.48550/arxiv.1706.03762"}
    assert {u["url"] for u in record["fulltext_urls"]} == {green["url"], "https://papers.example/vaswani.pdf"}
    assert record["cited_by"] == 100000 and record["open_access"] is True
    assert [v["kind"] for v in record["versions"]] == ["published", "preprint"]
    assert result["deduplicated_count"] == 1
    assert "1 preprint/version" in result["routing"]["ranking"]


@pytest.mark.asyncio
async def test_arxiv_record_and_journal_article_merge_on_title_author_and_year():
    preprint = arxiv("2104.00001v2")
    preprint.update(title="Staggered adoption designs", authors=["Brantly Callaway", "Pedro Sant'Anna"],
                    published_at="2020-12-01T00:00:00Z")
    journal = work("Staggered Adoption Designs.", doi="10.1016/j.jeconom.2020.12.001", year=2021,
                   authors=("Brantly Callaway", "Pedro H. C. Sant'Anna"), cited=5000)
    result = await engine({"arxiv": Provider([preprint]), "crossref": Provider([journal])}).search(
        "staggered adoption", sources=["arxiv", "crossref"])
    assert len(result["results"]) == 1
    record = result["results"][0]
    assert record["doi"] == "10.1016/j.jeconom.2020.12.001"
    assert record["identifiers"]["arxiv"] == "2104.00001v2"
    assert any(u["format"] == "pdf" and "arxiv.org/pdf" in u["url"] for u in record["fulltext_urls"])


@pytest.mark.asyncio
@pytest.mark.parametrize("a, b", [
    # generic titles never identify a work, even with the same author and year
    (work("Introduction", doi="10.1111/a"), work("Introduction", doi="10.2222/b")),
    (work("Editorial", ids={"pmid": "1"}), work("Editorial", doi="10.2222/b")),
    # two ordinary journal-article DOIs conflict
    (work("Conditional calibration for discovery control", doi="10.1111/a"),
     work("Conditional calibration for discovery control", doi="10.2222/b")),
    # different first author, or a year more than one apart without a preprint
    (work("Conditional calibration for discovery control", doi="10.1111/a"),
     work("Conditional calibration for discovery control", doi="10.2222/b", authors=("Bo Other",))),
    (work("Conditional calibration for discovery control", ids={"pmid": "1"}),
     work("Conditional calibration for discovery control", doi="10.2222/b", year=2018)),
    # conflicting PMIDs, even next to a preprint
    (work("Conditional calibration for discovery control", ids={"pmid": "1"}),
     work("Conditional calibration for discovery control", ids={"pmid": "2"})),
])
async def test_no_false_version_merges(a, b):
    result = await engine({"crossref": Provider([a]), "openalex": Provider([b])}).search(
        "query terms", sources=["crossref", "openalex"])
    assert len(result["results"]) == 2
    assert result["deduplicated_count"] == 0


@pytest.mark.asyncio
async def test_preprint_with_conflicting_pmid_year_gap_or_missing_authors_is_not_merged():
    def preprint(**changes):
        record = work("Conditional calibration for discovery control", doi="10.1101/2020.01.01.123456",
                      year=2020)
        record["work_type"] = "posted-content"
        return record | changes
    journal = work("Conditional calibration for discovery control", doi="10.1111/a", year=2021,
                   ids={"pmid": "7"})
    for other in (preprint(identifiers={"doi": "10.1101/2020.01.01.123456", "pmid": "8"}),
                  preprint(year=2012), preprint(authors=[])):
        result = await engine({"crossref": Provider([journal]), "openalex": Provider([other])}).search(
            "calibration", sources=["crossref", "openalex"])
        assert len(result["results"]) == 2, other
    merged = await engine({"crossref": Provider([journal]), "openalex": Provider([preprint()])}).search(
        "calibration", sources=["crossref", "openalex"])
    assert len(merged["results"]) == 1


@pytest.mark.asyncio
async def test_aggregator_doi_copy_merges_but_explicit_resolve_does_not_title_merge():
    original = work("Uber formal unentscheidbare Satze", doi="10.1007/bf01700692", year=1931,
                    authors=("Kurt Godel",))
    jstor = work("Uber formal unentscheidbare Satze", doi="10.2307/1234567", year=1931,
                 authors=("Godel, Kurt",))
    providers = {"crossref": Provider([original, jstor])}
    result = await engine(providers).search("formal unentscheidbare", sources=["crossref"])
    assert len(result["results"]) == 1
    assert result["results"][0]["doi"] == "10.1007/bf01700692"
    assert [v["kind"] for v in result["results"][0]["versions"]] == ["published", "mirror"]
    resolved = await engine(providers).resolve("10.1007/bf01700692", sources=["crossref"])
    assert [r["doi"] for r in resolved["results"]] == ["10.1007/bf01700692"]


@pytest.mark.asyncio
async def test_peer_review_record_ranks_below_the_article_it_reviews():
    review = work("Peer Review #1 of \"Staggered adoption designs\"", doi="10.7717/peerj.1/reviews/1",
                  kind="peer-review", authors=("Anon Reviewer",))
    article = work("Staggered adoption designs", doi="10.7717/peerj.1", cited=40)
    result = await engine({"crossref": Provider([review, article])}).search(
        "staggered adoption designs", sources=["crossref"])
    assert [r["doi"] for r in result["results"]] == ["10.7717/peerj.1", "10.7717/peerj.1/reviews/1"]
    assert "demoted 1" in result["routing"]["ranking"]


@pytest.mark.asyncio
async def test_hangul_query_ranks_matching_titles_first_and_unmatched_last():
    providers = {"crossref": Provider([work("English teaching methods", doi="10.1111/e"),
                                       work("한국어 형태소분석기의 성능 비교", doi="10.1111/k")])}
    result = await engine(providers).search("한국어 형태소 분석", sources=["crossref"])
    assert [r["doi"] for r in result["results"]] == ["10.1111/k", "10.1111/e"]
    assert "no query-term match" in result["routing"]["ranking"]


@pytest.mark.asyncio
async def test_detail_compact_is_small_and_full_keeps_the_previous_structure():
    records = [work(f"Topic study number {i} on spaced practice", doi=f"10.1111/{i}", year=2010 + i, cited=i * 10,
                    authors=("A One", "B Two", "C Three", "D Four"),
                    abstract="Spaced practice retrieval learning. " * 40,
                    locations=[{"url": f"https://repo.example/{i}.pdf", "format": "pdf", "access": "open",
                                "source": "crossref"}]) for i in range(12)]
    search = engine({"crossref": Provider(records), "pubmed": Provider(error=RuntimeError("down"))})
    full = await search.search("spaced practice", sources=["crossref", "pubmed"], limit=10)
    compact = await search.search("spaced practice", sources=["crossref", "pubmed"], limit=10,
                                  detail="compact")
    assert {"results", "warnings", "sources", "routing", "deduplicated_count", "related_work_pairs",
            "candidate_count", "filtered_count", "excluded_components", "status", "coverage",
            "related_work_candidate_count", "excluded_component_count"} <= set(full)
    assert len(full["results"]) == 10 and full["results"][0]["provenance"]
    assert set(compact) == {"status", "sources", "warnings", "routing", "counts", "results", "note"}
    assert compact["status"] == full["status"] == "partial"
    assert [s["source"] for s in compact["sources"]] == ["crossref", "pubmed"]
    assert compact["sources"][1]["status"] == "error" and compact["sources"][1]["error"] == "RuntimeError"
    assert compact["counts"]["returned"] == 10 and compact["counts"]["candidates"] == 12
    first = compact["results"][0]
    assert {"title", "authors", "year", "doi", "fulltext_url", "abstract", "sources"} <= set(first)
    assert first["authors"].endswith("et al.") and len(first["abstract"]) <= 300
    from local_crawler.ranking import estimate_tokens
    assert estimate_tokens(compact) <= 2500
    assert estimate_tokens(compact) < estimate_tokens(full) / 3
    # the compact result lists the same works in the same order as the full one
    assert [r["doi"] for r in compact["results"]] == [r["doi"] for r in full["results"]]


@pytest.mark.asyncio
async def test_statuses_stay_honest_with_larger_pools_and_cache_key_depends_on_pool_not_limit():
    p = Provider([work(str(i) + " topic words", doi=f"10.1111/{i}") for i in range(5)])
    search = engine({"crossref": p, "openalex": Provider(error=RuntimeError("boom"))})
    result = await search.search("topic words", sources=["crossref", "openalex"], limit=2)
    assert [s["status"] for s in result["sources"]] == ["ok", "error"]
    assert result["status"] == "partial"
    again = await search.search("topic words", sources=["crossref", "openalex"], limit=5)
    assert again["sources"][0]["cache_state"] == "hit" and len(p.calls) == 1


@pytest.mark.asyncio
async def test_structured_provider_error_code_is_surfaced_in_full_and_compact_status():
    class RateLimited:
        async def search(self, query, **options):
            return {"results": [], "warnings": ["Semantic Scholar rate-limited this request."],
                    "status": "error", "error": "Semantic Scholar rate-limited this request.",
                    "errors": [{"provider": "semanticscholar", "code": "rate_limited", "status_code": 429,
                                "retryable": True}]}

    providers = {"semanticscholar": RateLimited(), "crossref": Provider([paper(doi="10.9/x")])}
    full = await engine(providers).search("x", sources=list(providers), detail="full")
    assert next(s for s in full["sources"] if s["source"] == "semanticscholar")["error_code"] == "rate_limited"
    compact = await engine(providers).search("x", sources=list(providers), detail="compact")
    row = next(s for s in compact["sources"] if s["source"] == "semanticscholar")
    assert row["status"] == "error" and row["error"] == "rate_limited"


@pytest.mark.asyncio
async def test_seminal_cited_work_enters_top_ten_over_title_restating_minor_papers():
    minor = [work(f"Spaced practice retention in cohort {i}", doi=f"10.2/minor.{i}", cited=i % 7,
                  authors=(f"Author{i}",), abstract="Spaced practice and retention were measured.")
             for i in range(15)]
    seminal = work("Distributed learning and the testing effect", doi="10.1/seminal", year=2006, cited=4200,
                   authors=("H Roediger",), abstract="Spaced practice improves long-term retention.")
    result = await engine({"crossref": Provider(minor + [seminal])}).search(
        "spaced practice retention", sources=["crossref"], limit=10)
    titles = [r["title"] for r in result["results"]]
    assert len(titles) == 10 and "Distributed learning and the testing effect" in titles
    assert titles.index("Distributed learning and the testing effect") <= 1  # first influence slot


@pytest.mark.asyncio
async def test_off_topic_highly_cited_work_does_not_enter_the_top_ten():
    minor = [work(f"Spaced practice retention in cohort {i}", doi=f"10.2/minor.{i}", cited=i % 5,
                  authors=(f"Author{i}",), abstract="Spaced practice and retention were measured.")
             for i in range(12)]
    off = work("Deep residual learning", doi="10.3/off", cited=150000, authors=("K He",),
               abstract="Image recognition with residual networks and practice datasets.")
    result = await engine({"crossref": Provider(minor + [off])}).search(
        "spaced practice retention", sources=["crossref"], limit=10)
    titles = [r["title"] for r in result["results"]]
    assert "Deep residual learning" not in titles
    assert "below on-topic ones" in result["routing"]["ranking"]


@pytest.mark.asyncio
async def test_recent_query_uses_citations_per_year_for_the_influence_slots():
    old = work("Gradient boosting overview", doi="10.4/old", year=1995, cited=30000, authors=("O Old",),
               abstract="Gradient boosting for tabular models.")
    new = work("Efficient tabular models", doi="10.4/new", year=2024, cited=12000, authors=("N New",),
               abstract="Gradient boosting for tabular models at scale.")
    filler = [work(f"Gradient boosting tabular models study {i}", doi=f"10.4/f{i}", year=2020, cited=1,
                   authors=(f"F{i}",), abstract="Gradient boosting tabular models.") for i in range(4)]
    plain = await engine({"crossref": Provider([*filler, old, new])}).search(
        "gradient boosting tabular models", sources=["crossref"], limit=4)
    recent = await engine({"crossref": Provider([*filler, old, new])}).search(
        "gradient boosting tabular models", sources=["crossref"], limit=4, year_from=1990)
    assert plain["results"][1]["title"] == "Gradient boosting overview"
    assert recent["results"][1]["title"] == "Efficient tabular models"
    assert "citations per year" in recent["routing"]["ranking"]
    assert "citations per year" not in plain["routing"]["ranking"]


@pytest.mark.asyncio
async def test_informational_provider_warning_keeps_the_source_ok_but_real_warnings_stay_partial():
    note = "Some OpenAlex abstracts were incomplete or exceeded reconstruction limits."
    rec = work("Topic study", doi="10.5/a", cited=3, abstract="Topic study.")
    info = await engine({"openalex": Provider([rec], info_warnings=[note])}).search(
        "topic study", sources=["openalex"])
    assert info["sources"][0]["status"] == "ok" and info["status"] == "ok"
    assert any(note in w for w in info["warnings"])
    real = await engine({"openalex": Provider([rec], warnings=["OpenAlex most-cited request failed (HTTP 429)."],
                                              info_warnings=[note])}).search("topic study", sources=["openalex"])
    assert real["sources"][0]["status"] == "partial" and real["status"] == "partial"


@pytest.mark.asyncio
@pytest.mark.parametrize(("discipline", "canonical"), [
    ("history", "humanities"),
    ("History", "humanities"),
    ("art-history", "humanities"),
    ("political science", "social_sciences"),
    ("cognitive_science", "psychology"),
    ("machine_learning", "computer_science"),
    ("math", "mathematics"),
])
async def test_field_aliases_route_to_the_closest_existing_route(discipline, canonical):
    result = await engine({"crossref": Provider()}).search(
        "May Fourth Movement", sources=["crossref"], discipline=discipline)
    routing = result["routing"]
    assert routing["discipline"] == canonical
    assert routing["requested_discipline"] == discipline
    assert routing["discipline_fallback"] is False
    assert f"routed as {canonical}" in routing["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("discipline", ["sinology", "musicology", "", "   "])
async def test_unknown_discipline_searches_broadly_with_a_note(discipline):
    search = engine({"crossref": Provider(), "openalex": Provider(), "semanticscholar": Provider()})
    result = await search.search("Lu Xun enlightenment", discipline=discipline)
    routing = result["routing"]
    assert routing["discipline"] == "auto" and routing["discipline_fallback"] is True
    assert routing["selected_sources"] == ["crossref", "openalex", "semanticscholar"]
    assert routing["reason"].startswith("Discipline ") and "used auto" in routing["reason"]
    compact = await search.search("Lu Xun enlightenment", discipline=discipline, detail="compact")
    assert "used auto" in compact["routing"]


@pytest.mark.asyncio
async def test_non_string_discipline_is_still_rejected():
    with pytest.raises(ValueError, match="discipline must be a string"):
        await engine({"crossref": Provider()}).search("x", sources=["crossref"], discipline=3)


@pytest.mark.asyncio
@pytest.mark.parametrize("discipline", sorted(
    {"auto", "general", "multidisciplinary", "social_sciences", "humanities", "education",
     "philosophy", "psychology", "economics", "linguistics", "writing_language",
     "computer_science", "mathematics", "physics", "statistics", "engineering", "chemistry",
     "natural_sciences", "stem", "medicine", "biomedicine", "biomedical", "biology", "health",
     "life_sciences"}))
async def test_existing_route_names_keep_their_routing(discipline):
    providers = {name: Provider() for name in
                 ("arxiv", "crossref", "openalex", "semanticscholar", "europepmc", "pubmed", "eric")}
    routing = (await engine(providers).search("memory consolidation", discipline=discipline))["routing"]
    assert routing["discipline"] == discipline and routing["discipline_fallback"] is False
    assert not routing["reason"].startswith("Discipline ")


@pytest.mark.asyncio
async def test_slow_provider_times_out_without_blocking_other_sources():
    fast = Provider([paper("Working memory capacity", doi="10.1234/fast")])
    slow = Provider([paper("Working memory slow", doi="10.1234/slow")], delay=5)
    search = engine({"crossref": fast, "openalex": slow}, provider_timeout_seconds=0.05)
    result = await search.search("working memory", sources=["crossref", "openalex"])
    statuses = {s["source"]: s for s in result["sources"]}
    assert statuses["openalex"]["status"] == "timeout" and statuses["openalex"]["error_code"] == "timeout"
    assert statuses["crossref"]["status"] == "ok"
    assert [r["doi"] for r in result["results"]] == ["10.1234/fast"]
    assert any("timed out after 0.05 s" in w for w in result["warnings"])
    compact = await search.search("working memory", sources=["crossref", "openalex"], detail="compact",
                                  refresh=True)
    rows = {row["source"]: row for row in compact["sources"]}
    assert rows["openalex"]["status"] == "timeout" and rows["openalex"]["error"] == "timeout"
    assert isinstance(rows["crossref"]["seconds"], float)


@pytest.mark.asyncio
async def test_identifier_lookups_keep_the_longer_timeout():
    search = engine({"crossref": Provider()}, provider_timeout_seconds=0.05)

    async def resolve():
        return None
    resolve.__name__ = "resolve"
    assert search._timeout(resolve) == 60.0
    assert search._timeout(search.providers["crossref"].search) == 0.05
