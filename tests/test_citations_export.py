import json
from pathlib import Path

import pytest

from local_crawler.citations_export import ambiguous, export_citations, render_citations


@pytest.mark.parametrize("format", ["bibtex", "ris", "csl_json"])
@pytest.mark.parametrize("index", range(10))
def test_synthetic_export_golden_30(format, index):
    root = Path(__file__).parent / "fixtures" / "citations"
    records = json.loads((root / "records.json").read_text(encoding="utf-8"))
    expected = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    assert render_citations([records[index]], format)["content"] == expected[format][index]


def record(**changes):
    return {"title": "연구 {A} & B_é", "doi": "10.1234/test", "authors": ["WHO and Collaborators"],
            "published_at": "2024", "work_type": "journal-article", "metadata_basis": "resolved_provider",
            "provenance": [{"source_engine": "synthetic", "retrieved_at": "2026-12-06"}], **changes}


def test_literal_names_date_precision_duplicate_keys_and_escaping():
    rows = [record(), record(published_at="2024-02"), record(published_at="2024-02-29")]
    exported = render_citations(rows)
    assert exported["exported"] == 3
    keys = [item["citation_key"] for item in exported["items"]]
    assert keys[0].endswith("a") and keys[1].endswith("b") and keys[2].endswith("c")
    assert r"연구 \{A\} \& B\_é" in exported["content"]
    assert "author = {{WHO and Collaborators}}" in exported["content"]
    assert "date = {2024-02}" in exported["content"] and "date = {2024-02-29}" in exported["content"]
    assert exported["content"].encode("utf-8").decode("utf-8") == exported["content"]
    csl = json.loads(render_citations(rows, "csl_json")["content"])
    assert [r["issued"]["date-parts"] for r in csl] == [[[2024]], [[2024, 2]], [[2024, 2, 29]]]
    assert csl[0]["author"] == [{"literal": "WHO and Collaborators"}]
    assert keys == [i["citation_key"] for i in render_citations(rows)["items"]]


@pytest.mark.parametrize("changes", [
    {"identity_conflict": True}, {"ambiguous_url": True}, {"doi_ambiguous": True},
    {"bibliographic_link": {"status": "conflicting_session_metadata"}},
    {"bibliographic_link": {"status": "identity_conflict"}},
    {"doi_observations": [{"raw": "10.1234/other"}]},
    {"identifiers": {"doi": "10.1234/other"}},
    {"identifiers": {"pmid": ["1234", "5678"]}},
    {"identifiers": {"pmid": "1234"}, "bibliographic_source": {"identifiers": {"pmid": "5678"}}},
])
def test_ambiguous_identity_never_synthesizes(changes):
    raw = record(**changes, bibliographic_conflicts=[{"field": "identity"}])
    result = render_citations([raw])
    assert result["exported"] == 0
    assert result["content"] == ""
    assert result["items"][0]["status"] == "ambiguous"
    assert result["items"][0]["conflicts"] == [{"field": "identity"}]


def test_equivalent_doi_author_spelling_is_not_an_identity_conflict():
    raw = record(bibliographic_source={"doi": "https://doi.org/10.1234/TEST", "authors": ["W.H.O."]},
                 bibliographic_link={"status": "conflicting_session_metadata"},
                 bibliographic_conflicts=[{"field": "authors", "document": ["W.H.O."], "provider": ["WHO"]}])
    assert not ambiguous(raw)
    result = render_citations([raw])
    assert result["exported"] == 1 and result["items"][0]["conflicts"]


def test_structured_author_only_if_explicit_ris_injection_and_unverified_type():
    row = record(metadata_basis="page_extracted_unverified", authors=[{"family": "Lee", "given": "J"}],
                 title="Study\nER  -\nTY  - BOOK")
    csl = json.loads(render_citations([row], "csl_json")["content"])[0]
    assert csl["type"] == "webpage"
    assert csl["author"] == [{"family": "Lee", "given": "J"}]
    ris = render_citations([row], "ris")["content"]
    assert ris.startswith("TY  - ELEC\n") and ris.count("\nER  -") == 1
    assert "page_extracted_unverified" in ris


def test_timestamp_and_explicit_precision_and_incomplete_authors():
    row = record(published_at="2024-02-29T12:00:00Z", authors_truncated=True)
    exported = render_citations([row], "csl_json")
    assert json.loads(exported["content"])[0]["issued"]["date-parts"] == [[2024, 2, 29]]
    assert exported["items"][0]["authors_incomplete"] is True
    assert "author list may be incomplete" in exported["content"]
    row["date_precision"] = "year"
    assert json.loads(render_citations([row], "csl_json")["content"])[0]["issued"]["date-parts"] == [[2024]]


@pytest.mark.asyncio
async def test_callbacks_priority_and_stale_claim_guard():
    calls = []

    async def resolve(item):
        calls.append(item)
        return record(title="Provider", doi="10.1234/b")

    def archive(item):
        return record(title="Body B", doi="10.1234/b", bibliographic_source=record(title="Claim A", doi="10.1234/a"),
                      bibliographic_link={"status": "conflicting_session_metadata"})

    result = await export_citations(["archive:1"], resolve_item=resolve, archive_item=archive)
    assert result["exported"] == 0 and not calls
    result = await export_citations(["doi:10.1234/b"], resolve_item=resolve,
                                   archive_item=lambda item: record(title="Page", doi="10.1234/b"))
    assert "Provider" in result["content"] and "Page" not in result["content"]
    assert result["items"][0]["metadata_basis"] == "resolved_provider"
    result = await export_citations(["archive:2"], resolve=False,
                                   archive_item=lambda item: record(title="Page", bibliographic_source=record(title="Claim")))
    assert "Claim" in result["content"]
    assert result["items"][0]["metadata_basis"] == "archived_bibliographic_source"


@pytest.mark.asyncio
async def test_callback_failure_safe_and_page_fallback():
    def failure(item):
        raise RuntimeError("secret-key local-path")

    result = await export_citations(["anything"], resolve_item=failure, archive_item=lambda item: record())
    assert "secret-key" not in str(result)
    assert result["items"][0]["metadata_basis"] == "page_extracted_unverified"


@pytest.mark.parametrize("items", [[], [{}] * 51])
def test_item_bounds(items):
    with pytest.raises(ValueError):
        render_citations(items)


def test_output_byte_bound():
    with pytest.raises(ValueError, match="256 KiB"):
        render_citations([record(title="한" * 100000)])
    with pytest.raises(ValueError, match="256 KiB"):
        render_citations([record(provenance=[{"raw": "한" * 100000}])])
