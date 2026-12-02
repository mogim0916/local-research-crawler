"""Archive pagination preserves saved content, evidence, and usability signals."""

import copy
import json

import pytest

from local_crawler.response_projection import ARCHIVE_RESPONSE_MAX_BYTES, project_archive_response


def response_bytes(response):
    return len(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def field_json(page, field, max_chars=40_000):
    offset, parts = 0, []
    while True:
        result = project_archive_response(page, offset, max_chars, field=field)
        assert result["view"] == "field"
        assert result["field"] == field and result["encoding"] == "json"
        assert response_bytes(result) <= ARCHIVE_RESPONSE_MAX_BYTES
        section = result["value_json"]
        assert len(section) <= max_chars and result["offset"] == offset
        parts.append(section)
        if result["next_offset"] is None:
            assert result["truncated"] is False
            assert result["content_chars"] == sum(map(len, parts))
            return json.loads("".join(parts))
        assert result["truncated"] is True
        assert result["next_offset"] == offset + len(section) > offset
        offset = result["next_offset"]


def test_body_projection_keeps_citation_warning_usability_and_structural_counts():
    warning = "Original-source comparison found missing body text."
    review = {"decision": "hold_extraction", "reason": warning, "evidence": {"history": "x" * 65_000}}
    page = {
        "url": "https://example.org/article", "final_url": "https://example.org/actual-body",
        "title": "A paper", "engine": "jats", "authors": ["A Scholar"], "published_at": "2025-11-30",
        "identifiers": {"pmcid": "PMC123"}, "capture_id": "fixture-capture", "raw_sha256": "a" * 64,
        "source_provenance": {"url": "https://example.org/original"},
        "markdown": "원문 본문.\n" * 1000, "full_text": False, "body_present": True,
        "content_scope": "reviewed_unusable_extraction", "is_retracted": False, "warnings": [warning],
        "quality": {"body_usable": False, "status": "needs_review", "source_reviewed": False,
                    "body_usable_reasons": ["reviewed_extraction_hold"],
                    "reviewed_extraction_findings": [review], "resolved_extraction_findings": [review, review]},
        "tables": [{"xml": "<table>" + "x" * 30_000 + "</table>"}], "table_count": 2,
        "references": [{"value": "x" * 1000}] * 50, "references_truncated": True,
    }
    original = copy.deepcopy(page)
    result = project_archive_response(page, offset=12, max_chars=1500)
    assert result["markdown"] == page["markdown"][12:1512]
    assert result["offset"] == 12 and result["next_offset"] == 1512
    assert result["url"] == page["url"] and result["final_url"] == page["final_url"]
    assert result["authors"] == ["A Scholar"] and result["identifiers"] == {"pmcid": "PMC123"}
    assert result["source_provenance"] == page["source_provenance"]
    assert result["full_text"] is False and result["body_present"] is True
    assert result["quality"]["body_usable"] is False
    assert result["quality"]["reviewed_extraction_hold_present"] is True
    assert result["quality"]["reviewed_extraction_findings_count"] == 1
    assert result["quality"]["resolved_extraction_findings_count"] == 2
    assert result["warnings"] == [warning] and result["warnings_count"] == 1
    assert result["table_count"] == 2 and result["reference_count"] == 50
    assert result["references_truncated"] is True and result["is_retracted"] is False
    assert result["metadata_omitted"] is True
    assert {"/tables", "/references", "/quality/reviewed_extraction_findings"} <= set(result["metadata_fields"])
    assert "tables" not in result and "references" not in result
    assert response_bytes(result) < 7000
    result["warnings"].append("unrelated change")
    result["identifiers"]["pmcid"] = "different"
    assert page == original


def test_absolute_json_budget_adjusts_character_offsets_without_skipping_text():
    page = {"url": "https://example.org/large.pdf", "title": "A large PDF", "engine": "pypdf",
            "markdown": ('한😀\n\x01\\"' * 24_000) + "END", "quality": {"body_usable": None}}
    offset, parts = 0, []
    while True:
        excerpt = project_archive_response(page, offset, 40_000)
        assert response_bytes(excerpt) <= ARCHIVE_RESPONSE_MAX_BYTES
        assert excerpt["offset"] == offset and len(excerpt["markdown"]) < 40_000
        assert excerpt["quality"]["body_usable"] is None
        assert "full_text" not in excerpt
        parts.append(excerpt["markdown"])
        if excerpt["next_offset"] is None:
            assert excerpt["truncated"] is False
            break
        assert excerpt["next_offset"] == offset + len(excerpt["markdown"]) > offset
        offset = excerpt["next_offset"]
    assert "".join(parts) == page["markdown"]
    assert excerpt["content_chars"] == len(page["markdown"])


def test_field_pages_are_lossless_for_arrays_nested_keys_and_oversized_single_items():
    heavy = '<table>한글 😀 "a"\n\t\\</table>' * 5000
    page = {"url": "https://example.org/archive", "markdown": "body", "tables": [{"xml": heavy}],
            "quality": {"a~/b": {"~1": ["first", {"": "literal empty key"}]}},
            "references": [{"citation": f"Citation {index} 源"} for index in range(15)]}
    assert field_json(page, "tables") == page["tables"]
    assert field_json(page, "/tables/0/xml") == heavy
    assert field_json(page, "/quality/a~0~1b/~01/1/", max_chars=100) == "literal empty key"
    assert field_json(page, "references", max_chars=100) == page["references"]
    assert field_json(page, "") == page


def test_large_metadata_keeps_review_and_publication_signals_and_discloses_omissions():
    held = "Reviewed hold applies to this output."
    page = {"markdown": "A saved output", "full_text": False,
            "url": "https://example.org/" + "x" * 6000 + "/complete", "title": "The stored title",
            "quality": {"body_usable": False, "status": "needs_review",
                        "reviewed_extraction_findings": [{"decision": "hold_extraction", "reason": held}]},
            "warnings": ["Q" * 5000, *[f"ordinary-{index}" * 20 for index in range(20)], held],
            "publication_status_claims": [{"is_retracted": True, "evidence": "x" * 20_000},
                                          {"is_retracted": False}],
            "publication_update_relations": [{"type": "correction"}],
            "publication_dates": [{"date_type": "retracted"}],
            "source_provenance": {"article_type": "retraction_notice"}}
    result = project_archive_response(page, max_chars=100)
    assert "url" not in result and "/url" in result["metadata_fields"]
    assert result["full_text"] is False and result["quality"]["body_usable"] is False
    assert result["quality"]["reviewed_extraction_hold_present"] is True
    assert held in result["warnings"] and result["warnings_truncated"] is True
    assert result["warnings_count"] == len(page["warnings"]) and "/warnings" in result["metadata_fields"]
    assert result["publication_signals"] == {
        "retraction_related_labels": ["retracted", "retraction_notice"], "other_update_labels": ["correction"],
        "retraction_claim_present": True, "non_retraction_claim_present": True,
    }
    assert field_json(page, "/warnings") == page["warnings"]
    assert field_json(page, "url") == page["url"]
    assert field_json(page, "publication_status_claims") == page["publication_status_claims"]


def test_large_provenance_and_author_lists_do_not_hide_citations():
    url = "https://example.org/" + "x" * 4000
    page = {"markdown": "body", "url": url, "title": "Citable title", "engine": "jats",
            "authors": ["Author " + str(index) for index in range(1000)],
            "source_provenance": {"detail": "x" * 30_000},
            "permissions": {"scope": "x" * 30_000}, "quality": {"body_usable": False}}
    response = project_archive_response(page, max_chars=100)
    assert response["url"] == url and response["title"] == page["title"]
    assert response["quality"]["body_usable"] is False
    assert {"/authors", "/source_provenance", "/permissions"} <= set(response["metadata_fields"])
    assert field_json(page, "authors") == page["authors"]


@pytest.mark.parametrize("field", ["/tables/01", "/tables/-", "/tables/4", "unknown"])
def test_unknown_field_and_noncanonical_array_index_fail_explicitly(field):
    with pytest.raises(ValueError, match="Archive field does not exist"):
        project_archive_response({"markdown": "body", "tables": [0]}, field=field)


def test_malformed_pointer_escapes_are_rejected_and_null_values_are_recoverable():
    page = {"markdown": "body", "empty": None, "~2": "ordinary bare field name"}
    with pytest.raises(ValueError, match="Invalid archive field pointer"):
        project_archive_response(page, field="/~2")
    assert field_json(page, "~2") == page["~2"]
    assert field_json(page, "empty") is None
