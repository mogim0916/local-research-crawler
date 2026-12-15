"""Search-only lexical metadata on directly matched provider records."""

from copy import deepcopy

import pytest

from local_crawler.scholarly import _normalize_record, deduplicate_records
from test_kci import FakeFetcher, params, provider
from test_scholarly import Provider, engine


_DOI = "10.1234/second"
_PAPER = {"doi": _DOI, "title": "나비 이동 경로 분석", "authors": ["김이름"], "year": 2024}
_EXTRA = {"keywords": ["계절"], "title_english": "Seasonal butterfly movements"}
_XML = """<MetaData><outputData><result><total>2</total></result>
    <record><articleInfo article-id="ART901000001">
      <title-group><article-title lang="original">나비 이동 경로 평가</article-title></title-group>
      <doi>10.1234/first</doi></articleInfo></record>
    <record><articleInfo article-id="ART901000002">
      <title-group><article-title lang="original">나비 이동 경로 분석</article-title>
       <article-title lang="english">Seasonal butterfly movements</article-title></title-group>
      <keyword-group><keyword>계절</keyword></keyword-group>
      <doi>10.1234/SECOND</doi></articleInfo></record>
    </outputData></MetaData>"""


@pytest.mark.parametrize("query", ["나비 이동 계절", "seasonal 나비 이동"])
async def test_duplicate_article_keeps_kci_hints_in_either_order_and_only_when_selected(query):
    fetcher = FakeFetcher(_XML.encode())
    crossref = Provider([{"doi": "10.1234/first", "title": "나비 이동 경로 평가"},
                         {"doi": "https://doi.org/10.1234/SECOND", "title": _PAPER["title"],
                          "id": "doi:" + _DOI}])
    service = engine({"crossref": crossref, "kci": provider(fetcher)})
    try:
        scores = []
        for sources in (["crossref", "kci"], ["kci", "crossref"]):
            full = await service.search(query, sources=sources, limit=2)
            short = await service.search(query, sources=sources, limit=1, detail="compact")
            assert full["deduplicated_count"] == short["counts"]["merged"] == 2
            assert [r["doi"] for r in full["results"]] == [_DOI, "10.1234/first"]
            row = full["results"][0]
            assert row["source_engine"] == sources[0]
            assert row["id"] == ("doi:" + _DOI if sources[0] == "crossref" else "kci:ART901000002")
            assert row["identifiers"] == {"doi": _DOI}
            assert row["sources"] == [p["source_engine"] for p in row["provenance"]] == sources
            assert row["provenance"][sources.index("kci")]["record_id"] == "ART901000002"
            assert not row["fulltext_urls"] and row["open_access"] is None
            for field, value in _EXTRA.items():
                assert row[field] == value
                assert row.get(field + "_source", row["source_engine"]) == "kci"
            top, = short["results"]
            assert top["doi"] == _DOI and top["sources"] == sources
            assert top["lexical_match"] == row["lexical_match"] == {
                "status": "above_gate", "coverage": 0.667}
            assert not {"keywords", "title_english", "provenance", "keywords_source",
                        "title_english_source"} & top.keys()
            scores.append(row["relevance_score"])
            row["keywords"].append("caller edit")
        assert scores[0] == scores[1]

        only = await service.search(query, sources=["crossref"], limit=2)
        assert only["results"][0]["doi"] == "10.1234/first"
        assert all(not _EXTRA.keys() & row.keys() for row in only["results"])
        assert only["sources"][0]["cache_state"] == "hit"
        assert len(fetcher.calls) == len(crossref.calls) == 1
        assert params(fetcher)["title"] == crossref.calls[0][1] == query
    finally:
        await service.aclose()


def _deduplicate(*rows):
    records = [_normalize_record(_PAPER | fields, source) for source, fields in rows]
    return deduplicate_records(records)


def test_primary_fields_claims_and_ranking_inputs_stay_with_their_sources():
    left = _normalize_record(_PAPER | {"keywords": ["정본"], "cited_by": 20}, "kci")
    right = _normalize_record(_PAPER | _EXTRA | {"cited_by": 101, "rank_group": "classics",
                              "publication_status_claims": [{"provider": "openalex", "value": False}]},
                              "openalex")
    left.update(_order=0, _ranks={"kci": 1})
    right.update(_order=5, _ranks={"openalex:classics": 3})
    rows = [left, right]
    original = deepcopy(rows)
    [merged], warnings = deduplicate_records(rows)
    [exact], _ = deduplicate_records(rows, merge_versions=False)
    assert not warnings and "title_english" not in exact
    assert merged == exact | {"title_english": _EXTRA["title_english"], "title_english_source": "openalex"}
    assert merged["keywords"] == ["정본"] and merged["cited_by"] == 101
    assert merged["_ranks"] == {"kci": 1, "openalex:classics": 3} and merged["_order"] == 0
    assert rows == original


@pytest.mark.parametrize("primary, donor", [
    ({"doi": None}, {"doi": None}),  # matching title, author and year only
    ({"doi": None, "identifiers": {"pmid": "4"}}, {"identifiers": {"pmid": "4"}}),
    ({}, {"doi": "10.1101/second", "work_type": "preprint"}),
    ({}, {"doi": "10.2307/second"}),
    ({}, {"doi": _DOI, "work_type": "posted-content"}),
    ({"identifier_aliases": {"doi": ["10.5555/other"]}}, {"doi": "10.5555/other"}),
    ({}, {"doi": None, "identifier_aliases": {"doi": [_DOI]}}),
    ({}, {"doi": "10.1234/wrong", "identifiers": {"doi": _DOI}}),
    ({"id": "doi:10.1234/different"}, {}),
    ({"identifiers": {"pmcid": "PMC23.1"}}, {"identifiers": {"pmcid": "PMC23.2"}}),
    ({}, {"year": 2025}),
    ({}, {"authors": ["최다른"]}),
    ({}, {"title": "나비 이동 경로 분석 개정판"}),
    ({}, {"provenance": [{"source_engine": "crossref"}]}),
    ({}, {"provenance": [{"source": "other"}]}),
    ({}, {"provenance": [{"identifiers": {"doi": "10.5555/inconsistent"}}]}),
])
def test_identity_or_version_uncertainty_keeps_existing_merge_without_sharing(primary, donor):
    [row], _ = _deduplicate(("crossref", primary), ("kci", donor | _EXTRA))
    assert row["source_engine"] == "crossref" and row["merged_record_count"] == 2
    assert not _EXTRA.keys() & row.keys()


@pytest.mark.parametrize("other", [
    {"doi": "10.5555/other", "identifiers": {"pmid": "17"}},
    {"identifiers": {"pmid": "24"}},
])
def test_later_conflict_cannot_supplement_an_earlier_merge(other):
    rows, warnings = _deduplicate(("crossref", {"identifiers": {"pmid": "17"}}),
                                  ("kci", _EXTRA), ("pubmed", other))
    assert len(rows) == 2 and "conflicting" in warnings[0]
    assert rows[0]["sources"] == ["crossref", "kci"]
    assert all(not _EXTRA.keys() & row.keys() for row in rows)


@pytest.mark.parametrize("fields", [
    {"keywords": "계절", "title_english": ["seasonal"]},
    {"keywords": ["계절", None], "title_english": " "},
    {"keywords": ["a" * 201], "title_english": "a" * 30001},
    {"keywords": ["계절"] * 16},
    {"keywords": ["계절"], "keywords_source": "other"},
])
def test_malformed_or_misattributed_hints_do_not_spread(fields):
    [row], _ = _deduplicate(("crossref", {}), ("kci", fields))
    assert not _EXTRA.keys() & row.keys()


def test_multiple_donors_do_not_create_an_arbitrary_keyword_list():
    [row], _ = _deduplicate(("crossref", {}), ("kci", _EXTRA),
                             ("openalex", {"keywords": ["온도"]}))
    assert "keywords" not in row and "keywords_source" not in row
    assert row["title_english_source"] == "kci"


def test_two_distinct_records_from_the_same_donor_are_ambiguous():
    [row], _ = _deduplicate(("crossref", {}), ("kci", {"id": "kci:ART901000001"} | _EXTRA),
                             ("kci", {"id": "kci:ART901000002"}))
    assert row["merged_record_count"] == 3
    assert not _EXTRA.keys() & row.keys()


async def test_filter_gate_refresh_and_exact_lookup_remain_separate():
    rows = [_PAPER | {"open_access": True},
            _PAPER | {"doi": "10.1234/old", "year": 2020, "open_access": True},
            _PAPER | {"doi": "10.1234/closed", "open_access": False},
            _PAPER | {"doi": "10.1234/table", "work_type": "table", "open_access": True}]
    kci = Provider([row | {"keywords": ["새벽", "항로"]} for row in rows])
    service = engine({"crossref": Provider(rows), "kci": kci})
    sources = ["crossref", "kci"]
    options = {"sources": sources, "year_from": 2024, "open_access_only": True}
    try:
        full = await service.search("새벽 항로", **options)
        assert full["filtered_count"] == 3 and full["excluded_component_count"] == 1
        row, = full["results"]
        assert row["keywords_source"] == "kci" and row["doi"] == _DOI
        assert row["lexical_match"] == {"status": "none", "coverage": 0.0}
        kci.records = rows
        refreshed = await service.search("새벽 항로", refresh=True, **options)
        assert "keywords" not in refreshed["results"][0]
        kci.records = [_PAPER | _EXTRA]
        exact = await service.resolve(_DOI, sources=sources)
        assert exact["results"][0]["matched_identifier"] == "doi:" + _DOI
        assert not _EXTRA.keys() & exact["results"][0].keys()
        assert not any(key.startswith("_") for key in row)
    finally:
        await service.aclose()
