from copy import deepcopy
from hashlib import sha256

import pytest

from local_crawler.work_families import summarize_work_families


def captured(capture_id, byte, **extra):
    return {"id": capture_id, "raw_sha256": byte * 64, "status": "success",
            "fulltext_eligible": True, "discipline": "natural_sciences"} | extra


def asserted(relationship, left, right, **extra):
    return {"relationship": relationship, "evidence": {"basis": "source comparison"},
            "left": {"capture_id": left["id"], "raw_sha256": left["raw_sha256"]},
            "right": {"capture_id": right["id"], "raw_sha256": right["raw_sha256"]}} | extra


def doi_assertion(source, target, relation="is-version-of"):
    return {"provider": "crossref", "type": relation, "source_doi": source,
            "target_doi": target, "asserted_by": "subject"}


def test_reviewed_distinct_dois_resolve_only_the_already_joined_component():
    left = captured("preprint", "1", doi="10.48550/arxiv.1234.5678", canonical_url="https://example.org/work")
    right = captured("chapter", "1", doi="10.1234/chapter", canonical_url="https://example.org/work")
    rows = [left, right]
    before = deepcopy(rows)
    evidence = {"reviewed_relationships": [asserted("same_work", left, right)]}
    result = summarize_work_families(rows, evidence, replay_identity=True)
    assert result["provisional_work_count_after_known_relationships"] == 1
    assert result["pending_relationships"] == []
    assert result["resolved_doi_assertions"][0]["doi_assertions"] == ["10.1234/chapter", "10.48550/arxiv.1234.5678"]
    assert rows == before
    third = captured("unreviewed", "3", doi="10.1234/different", canonical_url="https://example.org/work")
    result = summarize_work_families(rows + [third], evidence, replay_identity=True)
    assert result["provisional_work_count_after_known_relationships"] == 2
    assert any(r["status"] == "conflicting_doi_assertions" for r in result["pending_relationships"])


def test_book_renditions_and_chapter_coverage_keep_exercise_sheet_distinct():
    book, mirror = captured("book", "1"), captured("preferred", "2")
    chapter, pdf = captured("chapter-html", "3"), captured("chapter-pdf", "4")
    alternate, alternate_html = captured("chapter-alt", "5"), captured("chapter-alt-html", "6")
    sheet = captured("practice-sheet", "7")
    evidence = {"reviewed_relationships": [
        asserted("same_work", mirror, book, prefer_left=True),
        asserted("same_work", chapter, pdf, prefer_left=True),
        asserted("same_work", pdf, alternate),
        asserted("same_work", alternate_html, chapter),
        asserted("contains", mirror, chapter),
    ]}
    rows = [book, mirror, chapter, pdf, alternate, alternate_html, sheet]
    before = deepcopy(rows)
    result = summarize_work_families(rows, evidence)
    assert result["provisional_admitted_rows"] == 7
    assert result["retained_capture_ids"] == ["practice-sheet", "preferred"]
    assert result["suppressed_capture_ids"]["chapter-alt"] == {
        "reason": "eligible_whole_work_covers_partial_unit", "representative_capture_id": "preferred",
    }
    assert result["certified_unique_main_text_works"] is None
    assert rows == before
    assert summarize_work_families(reversed(rows), evidence) == result

    absent_parent = [row | {"fulltext_eligible": False} if row["id"] in {"book", "preferred"}
                     else row for row in rows]
    result = summarize_work_families(absent_parent, evidence)
    assert result["retained_capture_ids"] == ["chapter-html", "practice-sheet"]
    assert result["suppressed_capture_ids"]["chapter-alt"]["reason"] == (
        "another_eligible_rendition_of_same_work"
    )


def test_stale_hash_edge_cannot_remove_an_admitted_chapter():
    book, chapter = captured("book", "1"), captured("chapter", "2")
    evidence = {"reviewed_relationships": [asserted("contains", book, chapter)]}
    result = summarize_work_families([book, chapter | {"raw_sha256": "3" * 64}], evidence)
    assert result["retained_capture_ids"] == ["book", "chapter"]
    assert result["pending_relationships"][0]["status"] == "capture_absent_or_raw_hash_changed"


def test_containment_cannot_accidentally_collapse_parent_into_its_own_chapter():
    book, chapter = captured("book", "1"), captured("chapter", "2")
    evidence = {"reviewed_relationships": [
        asserted("same_work", book, chapter), asserted("contains", book, chapter),
    ]}
    with pytest.raises(ValueError, match="Contradictory work identity/containment"):
        summarize_work_families([book, chapter], evidence)


def test_three_levels_use_the_retained_whole_work_for_each_partial_unit():
    book, chapter, section = captured("whole", "1"), captured("chapter", "2"), captured("section", "3")
    evidence = {"reviewed_relationships": [
        asserted("contains", book, chapter),
        asserted("contains", chapter, section),
    ]}

    result = summarize_work_families([book, chapter, section], evidence)

    assert result["retained_capture_ids"] == ["whole"]
    assert {key: entry["representative_capture_id"]
            for key, entry in result["suppressed_capture_ids"].items()} == {
        "chapter": "whole", "section": "whole",
    }


@pytest.mark.parametrize("chapter_admitted", [True, False])
def test_nested_branch_references_the_retained_whole_work(chapter_admitted):
    book, mirror = captured("book", "1"), captured("preferred-book", "2")
    first = captured("first-chapter", "3", fulltext_eligible=chapter_admitted)
    second, section = captured("second-chapter", "4"), captured("shared-section", "5")
    evidence = {"reviewed_relationships": [
        asserted("same_work", mirror, book, prefer_left=True),
        asserted("contains", book, first),
        asserted("contains", mirror, second),
        asserted("contains", first, section),
        asserted("contains", second, section),
    ]}

    result = summarize_work_families([book, mirror, first, second, section], evidence)

    assert result["retained_capture_ids"] == ["preferred-book"]
    assert result["pending_relationships"] == []
    assert {entry["representative_capture_id"]
            for entry in result["suppressed_capture_ids"].values()} == {"preferred-book"}
    assert result["suppressed_capture_ids"]["shared-section"]["reason"] == (
        "eligible_whole_work_covers_partial_unit"
    )


def test_several_unrelated_eligible_parents_require_coverage_review():
    parent, second, chapter = captured("first", "1"), captured("second", "2"), captured("chapter", "3")
    evidence = {"reviewed_relationships": [
        asserted("contains", parent, chapter), asserted("contains", second, chapter),
    ]}
    result = summarize_work_families([parent, second, chapter], evidence)
    assert result["provisional_work_count_after_known_relationships"] == 3
    assert result["pending_relationships"][0]["status"] == "ambiguous_eligible_containment"


def test_nested_coverage_from_independent_top_level_works_remains_ambiguous():
    first, second = captured("first-book", "1"), captured("second-book", "2")
    first_chapter, section = captured("first-chapter", "3"), captured("shared-section", "4")
    evidence = {"reviewed_relationships": [
        asserted("contains", first, first_chapter),
        asserted("contains", first_chapter, section),
        asserted("contains", second, section),
    ]}

    result = summarize_work_families([first, second, first_chapter, section], evidence)

    assert result["retained_capture_ids"] == ["first-book", "second-book", "shared-section"]
    assert result["suppressed_capture_ids"]["first-chapter"]["representative_capture_id"] == (
        "first-book"
    )
    assert result["pending_relationships"] == [{
        "relationship": "contains", "status": "ambiguous_eligible_containment",
        "capture_ids": ["first-book", "second-book"], "partial_capture_id": "shared-section",
    }]


def test_osf_versions_use_deposited_relations_and_keep_distinct_doi_spellings():
    first, second, third = ["10.31235/osf.io/ngr3d_v" + str(n) for n in range(1, 4)]
    rows = [
        captured("preprint-v1", "1", doi=first),
        captured("preprint-v2", "2", doi=second, work_relationships=[doi_assertion(second, first)]),
        captured("preprint-v3", "3", doi=third, work_relationships=[doi_assertion(third, second)]),
        captured("unlinked-suffix", "4", doi="10.31235/osf.io/ngr3d_v4"),
    ]
    result = summarize_work_families(rows)
    assert result["retained_capture_ids"] == ["preprint-v1", "unlinked-suffix"]
    assert result["matched_relationships"][0]["source_doi"] == second
    assert result["matched_relationships"][1]["source_doi"] == third
    assert rows[1]["doi"] == second


def test_arxiv_other_version_is_explicit_and_similar_umap_records_remain_separate():
    # UMAP's algorithm preprint and its software publication have separate scopes.
    umap = [
        captured("arxiv-umap", "1", doi="10.48550/arxiv.1802.03426", title="UMAP",
                 discovery_provider="arxiv", metadata_path="frozen/umap.json"),
        captured("joss-umap", "2", doi="10.21105/joss.00861", title="UMAP"),
    ]
    preprint_doi, journal_doi = "10.48550/arxiv.1004.4389", "10.1007/s10208-011-9099-z"
    preprint = captured("arxiv-cs", "3", doi=preprint_doi, discovery_provider="arxiv",
                        metadata_path="frozen/arxiv.json", related_publication_doi=journal_doi)
    journal = captured("journal-cs", "4", doi=journal_doi)
    result = summarize_work_families([*umap, preprint, journal])
    assert result["retained_capture_ids"] == ["arxiv-cs", "arxiv-umap", "joss-umap"]
    assert result["matched_relationships"][0]["type"] == "journal-doi"
    assert result["matched_relationships"][0]["target_doi"] == journal_doi
    assert preprint["doi"] == preprint_doi

    for unsafe in [preprint | {"metadata_path": None},
                   preprint | {"related_publication_doi": journal_doi + " 10.1000/other"}]:
        assert summarize_work_families([*umap, unsafe, journal])[
            "provisional_work_count_after_known_relationships"] == 4


def test_conflicting_dois_do_not_join_via_an_exact_raw_hash():
    first = captured("first", "1", doi="10.1000/first")
    second = captured("second", "1", doi="10.1000/second")
    result = summarize_work_families([first, second])
    assert result["retained_capture_ids"] == ["first", "second"]
    assert result["pending_relationships"][0]["status"] == "conflicting_doi_assertions"


def test_replay_projects_reviewed_containment_onto_newest_canonical_whole_work():
    canonical = "https://example.org/whole"
    old = captured("old-whole", "1", canonical_url=canonical,
                   fetched_at="2026-11-30T03:00:00+02:00")
    new = captured("new-whole", "2", canonical_url=canonical,
                   fetched_at="2026-11-30T02:00:00Z")
    chapter = captured("chapter", "3", fetched_at="2026-11-30T04:00:00Z")
    evidence = {"reviewed_relationships": [asserted("contains", old, chapter)]}

    result = summarize_work_families([old, new, chapter], evidence, replay_identity=True)

    assert result["retained_capture_ids"] == ["new-whole"]
    assert result["suppressed_capture_ids"]["old-whole"]["representative_capture_id"] == "new-whole"
    assert result["suppressed_capture_ids"]["chapter"] == {
        "reason": "eligible_whole_work_covers_partial_unit", "representative_capture_id": "new-whole",
    }


def test_replay_preserves_conflicting_dois_even_when_all_other_identities_match():
    matching = {"literal_body_sha256": "a" * 64, "work_id": "work:one",
                "canonical_url": "https://example.org/shared"}
    first = captured("first", "1", doi="10.1000/first", **matching)
    second = captured("second", "1", doi="10.1000/second", **matching)

    result = summarize_work_families([first, second], replay_identity=True)

    assert result["retained_capture_ids"] == ["first", "second"]
    assert not result["suppressed_capture_ids"]
    assert {row["relationship"] for row in result["pending_relationships"]} == {
        "same_raw_sha256", "same_literal_body_sha256", "same_work_id", "same_canonical_url",
    }
    for conflict in result["pending_relationships"]:
        assert conflict["status"] == "conflicting_doi_assertions"
        assert conflict["doi_assertions"] == ["10.1000/first", "10.1000/second"]


def test_replay_checks_doi_conflicts_in_the_connected_components_of_aliases():
    canonical = "https://example.org/shared"
    first = captured("first", "1", doi="10.1000/first")
    unlabeled = captured("unlabeled", "1", canonical_url=canonical)
    second = captured("second", "2", doi="10.1000/second", canonical_url=canonical)

    result = summarize_work_families([first, unlabeled, second], replay_identity=True)

    assert result["retained_capture_ids"] == ["first", "second"]
    assert result["suppressed_capture_ids"]["unlabeled"]["representative_capture_id"] == "first"
    conflict, = result["pending_relationships"]
    assert conflict["relationship"] == "same_canonical_url"
    assert conflict["doi_assertions"] == ["10.1000/first", "10.1000/second"]


def test_replay_uses_literal_text_identity_without_folding_a_superscript():
    superscript_hash = sha256("x²".encode("utf-8")).hexdigest()
    plain_hash = sha256(b"x2").hexdigest()
    old_digest = "a" * 64
    superscript = captured("superscript", "1", literal_body_sha256=superscript_hash,
                           normalized_body_sha256=old_digest)
    plain = captured("plain", "2", literal_body_sha256=plain_hash,
                     normalized_body_sha256=old_digest)
    copied = captured("superscript-mirror", "3", literal_body_sha256=superscript_hash,
                      fetched_at="2026-11-30T01:00:00Z")

    result = summarize_work_families([superscript, plain, copied], replay_identity=True)

    assert result["retained_capture_ids"] == ["plain", "superscript-mirror"]
    assert result["matched_relationships"][0]["relationship"] == "same_literal_body_sha256"


def test_failed_capture_never_increases_work_count():
    failed = captured("failed", "1", status="failed")
    result = summarize_work_families([failed])
    assert result["provisional_admitted_rows"] == 1
    assert result["inconsistent_admission_capture_ids"] == ["failed"]
    assert result["provisional_work_count_after_known_relationships"] == 0
