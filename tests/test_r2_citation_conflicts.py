"""Synthetic regressions for export claim disagreements; no external fixtures."""

import copy
import json

import pytest

from local_crawler.citations_export import export_citations, render_citations


def selected_record():
    selected = {
        "title": "Selected title", "authors": ["A. Author"], "year": 2024,
        "published_at": "2024", "landing_url": "https://example.org/preprint",
        "doi": "10.1234/selected", "work_type": None,
        "venue": "Conference venue", "source_engine": "repository",
        "metadata_basis": "resolved_provider",
    }
    selected["provenance"] = [
        {**copy.deepcopy(selected), "record_id": "preprint-1"},
        {**copy.deepcopy(selected), "source_engine": "index", "record_id": "index-1",
         "authors": ["Alex Author"], "landing_url": "https://example.org/conference",
         "work_type": "conference-paper", "venue": "Another venue"},
    ]
    return selected


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("title", "Different title"), ("authors", ["Different Author"]), ("year", 2023),
    ("published_at", "2024-02"), ("landing_url", "https://example.org/other"),
    ("work_type", "conference-paper"), ("venue", "Different venue"),
])
async def test_resolved_provenance_disagreements_retain_exact_claims(field, value):
    row = selected_record()
    row["provenance"][1][field] = value
    before = copy.deepcopy(row)
    result = await export_citations(["synthetic"], "csl_json", resolve_item=lambda _: row)
    conflict = next(c for c in result["items"][0]["conflicts"] if c["field"] == field)
    assert conflict["provider"] == row[field]
    assert value in conflict["provider_claims"]
    assert result["items"][0]["provenance"] == row["provenance"]
    assert row == before
    citation = json.loads(result["content"])[0]
    assert citation["author"] == [{"literal": "A. Author"}]
    assert citation["issued"]["date-parts"] == [[2024]]


@pytest.mark.asyncio
async def test_resolved_and_page_conflicts_are_merged_without_losing_evidence():
    row = selected_record()
    row["bibliographic_conflicts"] = [{"field": "old-claim"}]
    row["conflicts"] = [{"field": "resolver"}]
    page = {"title": "page", "doi": row["doi"],
            "bibliographic_conflicts": [{"field": "page"}], "conflicts": [{"field": "page-claim"}]}
    result = await export_citations(["synthetic"], resolve_item=lambda _: row,
                                    archive_item=lambda _: page)
    fields = {c["field"] for c in result["items"][0]["conflicts"]}
    assert {"old-claim", "resolver", "page", "page-claim", "authors", "work_type"} <= fields


@pytest.mark.parametrize("format,forbidden", [
    ("bibtex", "journal ="), ("ris", "JO  -"), ("csl_json", '"container-title"'),
])
def test_merged_venue_without_doi_matched_claim_is_omitted_with_reason(format, forbidden):
    row = selected_record()
    for claim in row["provenance"]:
        claim.pop("venue")
    result = render_citations([row], format)
    assert forbidden not in result["content"]
    assert result["items"][0]["venue"]["status"] == "omitted"
    assert result["items"][0]["venue"]["value"] == row["venue"]
    assert result["items"][0]["venue"]["reason"]
    assert "Venue omitted" in result["content"]


def test_explicit_venue_claim_requires_the_selected_doi_and_reports_its_source():
    row = selected_record()
    row["provenance"][0].pop("venue")
    row["provenance"][1]["venue"] = row["venue"]
    row["provenance"][1]["doi"] = "10.1234/other-version"
    denied = render_citations([row], "csl_json")
    assert "container-title" not in json.loads(denied["content"])[0]
    row["provenance"][1]["doi"] = row["doi"]
    allowed = render_citations([row], "csl_json")
    assert json.loads(allowed["content"])[0]["container-title"] == row["venue"]
    assert allowed["items"][0]["venue"]["sources"][0]["source_engine"] == "index"


@pytest.mark.parametrize("changes", [
    {"doi": "10.1234/other"}, {"landing_url": "https://example.org/conference"},
    {"source_engine": "different-provider"}, {"venue": "Different venue"},
])
def test_single_claim_does_not_attribute_a_venue_across_different_providers_or_versions(changes):
    row = selected_record()
    claim = row["provenance"][0]
    claim.pop("venue")
    claim.update(changes)
    row["provenance"] = [claim]
    result = render_citations([row], "csl_json")
    assert "container-title" not in json.loads(result["content"])[0]
    assert result["items"][0]["venue"]["status"] == "omitted"


def test_single_provider_record_and_journal_alias_have_traceable_venue_claims():
    row = selected_record()
    row["provenance"] = [row["provenance"][0]]
    row["provenance"][0].pop("venue")
    single = render_citations([row], "csl_json")
    assert json.loads(single["content"])[0]["container-title"] == row["venue"]
    assert single["items"][0]["venue"]["sources"][0]["doi"] == row["doi"]
    row["provenance"][0]["journal"] = "Different Journal"
    result = render_citations([row], "csl_json")
    assert next(c for c in result["items"][0]["conflicts"]
                if c["field"] == "venue")["provider_claims"] == ["Different Journal"]
    assert "container-title" not in json.loads(result["content"])[0]


@pytest.mark.asyncio
async def test_archived_claim_conflicts_and_dict_provenance_are_preserved():
    claim = selected_record()
    claim["provenance"] = claim["provenance"][1]
    page = {"title": "page", "doi": claim["doi"], "bibliographic_source": claim,
            "conflicts": [{"field": "page-evidence"}]}
    result = await export_citations(["archive:1"], resolve=False, archive_item=lambda _: page)
    fields = {c["field"] for c in result["items"][0]["conflicts"]}
    assert {"page-evidence", "authors", "work_type"} <= fields


def test_missing_claim_values_do_not_invent_disagreements_or_dates():
    row = {"title": "A title", "year": 2024, "metadata_basis": "resolved_provider",
           "provenance": [{"source_engine": "one", "title": "A title"},
                          {"source_engine": "two", "title": "A title", "published_at": None}]}
    result = render_citations([row], "csl_json")
    assert result["items"][0]["conflicts"] == []
    assert json.loads(result["content"])[0]["issued"]["date-parts"] == [[2024]]


def test_identity_ambiguity_still_excludes_even_with_claim_disagreements():
    row = selected_record()
    row["identity_conflict"] = True
    result = render_citations([row])
    assert result["exported"] == 0
    assert result["content"] == ""
