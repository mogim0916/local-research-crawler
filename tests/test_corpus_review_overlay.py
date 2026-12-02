import hashlib
import json
from copy import deepcopy

import pytest

from local_crawler.corpus_review_overlay import apply_review_decisions, attach_reviewed_extraction_findings
from local_crawler.work_families import summarize_work_families


def captured(capture_id, **extra):
    return {"id": capture_id, "status": "success", "fulltext_eligible": True,
            "discipline": "psychology", "raw_sha256": "1" * 64, "page_sha256": "2" * 64} | extra


def evidence(*decisions):
    return {"schema_version": "expansion-corpus-review-decisions-1", "decisions": decisions}


def decision(capture, action, **extra):
    return {"capture_id": capture["id"], "raw_sha256": capture["raw_sha256"],
            "page_sha256": capture["page_sha256"], "decision": action, "reason": "Reviewed raw",
            "applies_to": "source_identity", "evidence": {"scope": "primary article opening"}} | extra


def test_source_role_exclusion_survives_parser_replay_and_preserves_capture():
    listing = captured("catalog", content_role="main_text")
    blank = decision(listing, "exclude_main_text", content_role="metadata")
    replay = listing | {"page_sha256": "3" * 64}
    rows, report = apply_review_decisions([replay], evidence(blank))
    assert report["admission_exclusions_applied"] == 1
    assert rows[0]["content_role"] == "metadata"
    assert rows[0]["fulltext_eligible"] is False
    assert replay["fulltext_eligible"] is True
    assert rows[0]["page_sha256"] == "3" * 64
    assert rows[0]["raw_sha256"] == listing["raw_sha256"]


def test_different_discipline_retains_admission_and_separate_discovery_label():
    article = captured("research")
    topic = decision(article, "topic_mismatch", reviewed_primary_discipline="computer_science")
    rows, report = apply_review_decisions([article], evidence(topic))
    assert rows[0]["fulltext_eligible"] is True
    assert rows[0]["discipline"] == "psychology"
    assert rows[0]["reviewed_primary_discipline"] == "computer_science"
    assert report["topic_mismatches_among_admitted_rows"] == 1
    assert not report["admission_exclusions_applied"]
    count = summarize_work_families(rows)
    assert count["provisional_by_discovery_intent"] == {"psychology": 1}
    assert count["reviewed_primary_discipline_counts_for_retained_works"] == {"computer_science": 1}


def test_old_extraction_finding_cannot_exclude_a_new_replay():
    article = captured("research")
    hold = decision(article, "hold_extraction", applies_to="extraction_revision")
    rows, report = apply_review_decisions([article], evidence(hold))
    assert rows[0]["full_text_eligibility"] == "needs_review"
    assert report["admission_exclusions_applied"] == 1
    replay = article | {"page_sha256": "3" * 64}
    rows, report = apply_review_decisions([replay], evidence(hold))
    assert rows == [replay]
    assert report["pending_decisions"][0]["status"] == "reviewed_page_revision_no_longer_current"


def test_explicit_literal_hold_survives_metadata_only_changes_but_not_body_or_raw_changes():
    article = captured("research", literal_body_sha256="4" * 64)
    hold = decision(article, "hold_extraction", applies_to="literal_markdown", markdown_sha256="4" * 64)
    changed_metadata = article | {"page_sha256": "3" * 64}
    rows, report = apply_review_decisions([changed_metadata], evidence(hold))
    assert rows[0]["fulltext_eligible"] is False and not report["pending_decisions"]
    for changed in (article | {"literal_body_sha256": "5" * 64}, article | {"raw_sha256": "6" * 64}):
        rows, report = apply_review_decisions([changed], evidence(hold))
        assert rows[0]["fulltext_eligible"] is True and len(report["pending_decisions"]) == 1
    rows, report = apply_review_decisions([changed_metadata], evidence(hold | {"require_page_sha256": True}))
    assert rows[0]["fulltext_eligible"] is True
    assert report["pending_decisions"][0]["status"] == "reviewed_page_revision_no_longer_current"
    invalid = hold | {"require_page_sha256": True}
    invalid.pop("page_sha256")
    with pytest.raises(ValueError, match="Invalid corpus review"):
        apply_review_decisions([article], evidence(invalid))


def test_runtime_literal_hold_preserves_body_but_marks_it_unusable():
    page = {"url": "https://example.org/paper.pdf", "markdown": "Reviewed bad equation α² = 2",
            "full_text": True, "quality": {"status": "ok", "reasons": ["generic"],
                                             "body_usable_reasons": ["existing_pdf_reason"]}, "warnings": []}
    article = captured("held")
    hold = decision(article, "hold_extraction", applies_to="literal_markdown",
                    markdown_sha256=hashlib.sha256(page["markdown"].encode()).hexdigest(),
                    evidence={"source_url": page["url"], "basis": "Rendered original equation"})
    result = attach_reviewed_extraction_findings(page, evidence(hold), raw_sha256=article["raw_sha256"])
    assert result["markdown"] == page["markdown"] and page["full_text"] is True
    assert result["full_text"] is False and result["content_scope"] == "reviewed_unusable_extraction"
    assert result["quality"]["body_usable"] is False
    assert result["quality"]["reasons"] == ["generic"]
    assert result["quality"]["body_usable_reasons"] == ["existing_pdf_reason", "reviewed_extraction_hold"]
    assert hold["reason"] in result["warnings"]
    assert attach_reviewed_extraction_findings(page, evidence(hold)) == result
    for changed in (page | {"markdown": "Correct equation α² ≠ 2"}, page | {"url": "https://example.org/other.pdf"}):
        assert attach_reviewed_extraction_findings(changed, evidence(hold)) == changed
    assert attach_reviewed_extraction_findings(page, evidence(hold), raw_sha256="9" * 64) == page


def test_current_raw_bytes_required_and_conflicting_decisions_rejected():
    article = captured("research")
    exclude = decision(article, "exclude_main_text")
    new_raw = article | {"raw_sha256": "3" * 64}
    rows, report = apply_review_decisions([new_raw], evidence(exclude))
    assert rows[0]["fulltext_eligible"] is True
    assert report["pending_decisions"][0]["status"] == "capture_absent_or_raw_hash_changed"
    with pytest.raises(ValueError, match="Conflicting corpus review decisions"):
        apply_review_decisions([article], evidence(exclude, exclude))


def test_extraction_warning_binds_to_url_and_exact_output_without_overwriting_body():
    article = captured("reviewed-pdf")
    page = {"url": "https://example.org/study.pdf", "markdown": "Observed misreading: P50.04",
            "quality": {"status": "needs_review", "replacement_characters": 0},
            "warnings": ["Existing warning"]}
    annotate = decision(article, "annotate_extraction", applies_to="extraction_revision",
                        evidence={"source_url": page["url"], "locator": "Page 2 statistical results"},
                        markdown_sha256=hashlib.sha256(page["markdown"].encode()).hexdigest())
    review = evidence(annotate)
    warned = attach_reviewed_extraction_findings(page, review, raw_sha256=article["raw_sha256"])
    assert warned["markdown"] == page["markdown"]
    assert warned["quality"]["reviewed_extraction_findings"] == [annotate]
    assert warned["quality"]["replacement_characters"] == 0
    assert warned["warnings"] == ["Existing warning", annotate["reason"]]
    assert page["warnings"] == ["Existing warning"]
    assert attach_reviewed_extraction_findings(warned, review) == warned
    invalid_pages = [page | {"url": "https://example.org/different.pdf"},
                     page | {"markdown": "Fixed interpretation: P=0.04"}]
    for invalid in invalid_pages:
        assert attach_reviewed_extraction_findings(invalid, review) == invalid
    assert attach_reviewed_extraction_findings(page, review, raw_sha256="3" * 64) == page

    corrected_capture = article | {"page_sha256": "4" * 64}
    rows, report = apply_review_decisions([corrected_capture], review)
    assert rows == [corrected_capture]
    assert report["reviewed_extraction_warning_rows"] == 0
    rows, report = apply_review_decisions([article], review)
    assert rows[0]["fulltext_eligible"]
    assert report["reviewed_extraction_warning_rows"] == 1
    assert report["admission_exclusions_applied"] == 0


@pytest.fixture
def table_annotation():
    capture = captured("repaired-table")
    page = {"capture_id": capture["id"], "raw_sha256": capture["raw_sha256"],
            "url": "https://example.org/article.xml", "markdown": "Unchanged body.",
            "tables": [{"id": "Tab2", "alt": "Recovered description β²"}],
            "warnings": ["Generic table layout is unverified."], "full_text": True}
    annotation = decision(
        capture, "annotate_extraction", applies_to="literal_markdown", reason="Table alt missing from saved data.",
        markdown_sha256=hashlib.sha256(page["markdown"].encode("utf-8")).hexdigest(),
        evidence={"source_url": page["url"], "locator": "Table Tab2"},
    )
    canonical_decision = json.dumps(annotation, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    canonical_tables = '[{"alt":"Recovered description β²","id":"Tab2"}]'
    resolution = {"capture_id": capture["id"], "source_url": page["url"], "raw_sha256": capture["raw_sha256"],
                  "markdown_sha256": annotation["markdown_sha256"], "field": "tables",
                  "field_sha256": hashlib.sha256(canonical_tables.encode("utf-8")).hexdigest(),
                  "annotation_sha256": hashlib.sha256(canonical_decision.encode("utf-8")).hexdigest()}
    review = evidence(annotation) | {"annotation_resolutions": [resolution]}
    return page, annotation, resolution, review


def test_exact_table_repair_resolves_only_specific_annotation_and_records_history(table_annotation):
    page, annotation, resolution, review = table_annotation
    flagged = attach_reviewed_extraction_findings(page, evidence(annotation))
    before = deepcopy(flagged)
    repaired = attach_reviewed_extraction_findings(flagged, review, raw_sha256=page["raw_sha256"])
    assert flagged == before
    assert repaired is not flagged
    assert repaired["quality"]["reviewed_extraction_findings"] == []
    history = [{"annotation": annotation, "resolution": resolution}]
    assert repaired["quality"]["resolved_extraction_findings"] == history
    assert repaired["warnings"] == page["warnings"]
    assert repaired["markdown"] == page["markdown"] and repaired["tables"] == page["tables"]
    assert attach_reviewed_extraction_findings(repaired, review) == repaired
    fresh = attach_reviewed_extraction_findings(page, review)
    assert fresh["warnings"] == page["warnings"]
    assert fresh["quality"]["resolved_extraction_findings"] == history

    reverted = repaired | {"tables": [{"id": "Tab2"}]}
    warned_again = attach_reviewed_extraction_findings(reverted, review)
    assert warned_again["quality"]["reviewed_extraction_findings"] == [annotation]
    assert warned_again["quality"]["resolved_extraction_findings"] == history
    assert annotation["reason"] in warned_again["warnings"]


@pytest.mark.parametrize(("changes", "kwargs"), [
    ({"tables": [{"id": "Tab2", "alt": "Different alt in otherwise identical Markdown."}]}, {}),
    ({"tables": [{"id": "Tab2", "alt": float("nan")}]}, {}),
    ({"url": "https://example.org/other.xml"}, {}),
    ({"capture_id": "unreviewed-capture"}, {}),
    ({"raw_sha256": "8" * 64}, {}),
    ({"raw_sha256": "8" * 64}, {"raw_sha256": "1" * 64}),
    ({}, {"raw_sha256": "8" * 64}),
])
def test_table_resolution_does_not_clear_warning_on_identity_or_payload_mismatch(table_annotation, changes, kwargs):
    page, annotation, _, review = table_annotation
    flagged = attach_reviewed_extraction_findings(page, evidence(annotation)) | changes
    result = attach_reviewed_extraction_findings(flagged, review, **kwargs)
    assert result["quality"]["reviewed_extraction_findings"] == [annotation]
    assert annotation["reason"] in result["warnings"]
    assert "resolved_extraction_findings" not in result["quality"]


def test_table_resolution_preserves_holds_and_other_warnings_for_same_capture(table_annotation):
    page, annotation, _, review = table_annotation
    hold = annotation | {"decision": "hold_extraction", "reason": "Body equations are unusable."}
    other = annotation | {"evidence": annotation["evidence"] | {"locator": "Unrelated caption"}}
    flagged = attach_reviewed_extraction_findings(page, evidence(annotation, hold, other))
    flagged = flagged | {"quality": flagged["quality"] | {"body_text_usable": False}}
    result = attach_reviewed_extraction_findings(flagged, review | {"decisions": [annotation, hold, other]})
    assert result["quality"]["reviewed_extraction_findings"] == [hold, other]
    assert result["warnings"] == flagged["warnings"]
    assert result["full_text"] is False and result["content_scope"] == "reviewed_unusable_extraction"
    assert result["quality"]["body_usable"] is False and result["quality"]["body_text_usable"] is False
    assert result["quality"]["body_usable_reasons"] == ["reviewed_extraction_hold"]


def test_table_resolution_preserves_preexisting_ineligibility_and_generic_warnings(table_annotation):
    page, annotation, _, review = table_annotation
    page = page | {"full_text": False, "content_scope": "reviewed_unusable_extraction",
                   "quality": {"body_usable": False, "body_text_usable": False, "status": "needs_review"},
                   "warnings": [*page["warnings"], annotation["reason"]]}
    result = attach_reviewed_extraction_findings(page, review)
    assert result["warnings"] == page["warnings"]
    assert result["full_text"] is False and result["content_scope"] == page["content_scope"]
    assert result["quality"]["body_usable"] is False and result["quality"]["body_text_usable"] is False
    assert result["quality"]["status"] == "needs_review"
