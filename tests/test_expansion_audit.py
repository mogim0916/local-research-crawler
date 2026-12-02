import hashlib
import importlib.util
import json
import sqlite3
from io import BytesIO
from pathlib import Path

from pypdf import PdfWriter
import pytest

SPEC = importlib.util.spec_from_file_location("expansion_audit", Path(__file__).resolve().parents[1] / "scripts/audit_expansion_corpus.py")
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def captured(tmp_path, identity="one", **overrides):
    markdown = "A preserved and independently identifiable research body."
    page = {"title": "A study", "markdown": markdown, "engine": "text", "identifiers": {"doi": "10.1234/STUDY"}}
    row = {"id": identity, "status": "success", "content_role": "main_text", "fulltext_eligible": True,
           "chars": len(markdown), "parser_revision_sha256": "capture-revision", "fetched_at": "2026-11-30T12:00:00Z",
           "doi": "https://doi.org/10.1234/study", "canonical_url": "https://example.org/study#section", **overrides}
    for kind, data in {"raw": b"raw source", "page": json.dumps(page).encode(), "text": markdown.encode()}.items():
        path = tmp_path / f"{identity}.{kind}"
        path.write_bytes(data)
        row[kind + "_path"] = path.name
        row[kind + "_sha256"] = hashlib.sha256(data).hexdigest()
    return row


def replayed(tmp_path, identity="one", markdown="Literal research body.", retained=True):
    original = captured(tmp_path, identity)
    row = dict(original)
    row.update(original_capture_id=identity, original_extraction_lineage=original,
               historical_artifacts={kind: {"path": original[kind + "_path"],
                                            "recorded_sha256": original[kind + "_sha256"],
                                            "current_sha256": original[kind + "_sha256"], "status": "verified"}
                                     for kind in ("raw", "page", "text")},
               reprocessed_at="2026-11-30T13:00:00Z", replay_parser_revision_sha256="new-parser",
               reparse_status="success", retained_work_representative=retained,
               literal_body_sha256=audit.sha(markdown.encode()), literal_body_hash_algorithm="sha256_exact_utf8_markdown_v1",
               normalized_body_sha256=audit.sha(markdown.encode()), chars=len(markdown))
    page = {"url": original["canonical_url"], "markdown": markdown, "title": "A study", "engine": "text",
            "capture_id": identity, "raw_sha256": row["raw_sha256"], "extraction_revision_sha256": "new-parser",
            "fetched_at": original["fetched_at"], "published_at": None}
    for kind, data in {"page": json.dumps(page).encode(), "text": markdown.encode()}.items():
        path = tmp_path / f"{identity}.replay.{kind}"
        path.write_bytes(data)
        row[kind + "_path"] = path.name
        row[kind + "_sha256"] = audit.sha(data)
    return row, page


def test_streaming_manifest_covers_invalid_row_and_flags_duplicate_without_merging(tmp_path):
    first = captured(tmp_path)
    second = captured(tmp_path, "two", baseline=True, replay_parser_revision_sha256="replay-revision")
    source = (json.dumps(first) + "\nnot-json\n\n" + json.dumps(second) + "\n").encode()
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_bytes(source)
    result = audit.audit_manifest(manifest, root=tmp_path)
    assert result["snapshot_sha256"] == hashlib.sha256(source).hexdigest()
    assert result["manifest"]["nonblank_rows_covered"] == 3
    assert result["manifest"]["malformed_rows"] == 1
    assert result["summary"]["scope_counts"] == {"expansion": 1, "baseline": 1}
    assert result["rows"][1]["manifest_line"] == 2
    assert result["rows"][2]["capture_provenance"]["parser_revision_sha256"] == "capture-revision"
    assert result["rows"][2]["parser_revision"] == "replay-revision"
    assert "replay_lineage_incomplete" in result["rows"][2]["provenance_gaps"]
    duplicates = result["duplicate_candidates"]["doi"]
    assert duplicates[0]["value"] == "10.1234/study" and len(duplicates[0]["rows"]) == 2
    assert duplicates[0]["classification"] == "identity_or_version_candidate_no_automatic_merge"
    assert result["counting_cautions"]["certified_unique_main_text_work_count"] is None


def test_hash_mismatch_and_outside_workspace_paths_are_integrity_errors(tmp_path):
    row = captured(tmp_path)
    row["raw_sha256"] = "0" * 64
    row["original_page_path"] = "../unrelated.json"
    result = audit.audit_row(row, root=tmp_path)
    assert "raw_hash_mismatch" in result["integrity_errors"]
    assert "original_page_path_outside_workspace" in result["integrity_errors"]
    assert result["artifacts"]["raw"]["sha256"] != "0" * 64


def test_missing_legacy_expected_hash_is_provenance_gap_not_old_capture_failure(tmp_path):
    row = captured(tmp_path, baseline=True)
    del row["page_sha256"]
    del row["parser_revision_sha256"]
    result = audit.audit_row(row, root=tmp_path)
    assert result["integrity_errors"] == []
    assert "page_expected_hash_not_recorded" in result["provenance_gaps"]
    assert "successful_capture_parser_revision_not_recorded" in result["provenance_gaps"]


def test_jats_independently_finds_image_table_alt_supplement_and_excludes_nested_article():
    raw = b'''<pmc-articleset><article article-type="research-article" xmlns:xlink="http://www.w3.org/1999/xlink">
    <front><article-meta><article-id pub-id-type="pmcid">PMC123</article-id></article-meta></front>
    <body><sec id="s1"><title>Results</title><p>A sufficiently long paragraph that remains present in the extracted research output.</p>
    <table-wrap id="T1"><caption><p>Image table caption.</p></caption><graphic xlink:href="table.png"/>
    <alt-text>A detailed description of the image table that is absent from the saved extraction.</alt-text></table-wrap>
    <xref ref-type="supplementary-material" rid="S1">Supplement</xref></sec></body>
    <back><supplementary-material id="S1"><media xlink:href="experiment.zip"/></supplementary-material></back>
    <sub-article><body><p>Nested article must not count as primary prose.</p><fig id="nested"/></body></sub-article>
    </article></pmc-articleset>'''
    page = {"markdown": '<a id="s1"></a>A sufficiently long paragraph that remains present in the extracted research output. table.png <a href="#S1">Supplement</a>',
            "sections": [{"id": "s1"}], "tables": [{"id": "T1", "xml": ""}], "figures": [], "references": [], "math": []}
    result = audit.jats_diagnostics(raw, page)
    assert result["status"] == "checked"
    assert result["primary_body_counts"]["all_p"] == 2
    assert result["primary_body_counts"]["prose_p_excluding_caption_table_note_box"] == 1
    assert result["primary_counts"]["fig"] == 0
    assert result["image_only_tables"]["count"] == 1
    assert result["alt_text_anchor_signals"]["count"] == 1
    assert result["unrepresented_asset_hrefs"]["examples"] == ["experiment.zip"]
    assert result["unresolved_markdown_local_links"]["examples"] == ["S1"]
    assert result["paragraph_anchor_signals"]["count"] == 0


def test_xml_entities_never_expand_and_multiple_primary_articles_are_ambiguous():
    raw = b'<!DOCTYPE article [<!ENTITY example "expanded">]><article><body><p>&example;</p></body></article>'
    assert audit.jats_diagnostics(raw, {})["status"] == "xml_entity_rejected"
    assert audit.jats_diagnostics(b"<pmc-articleset><article/><article/></pmc-articleset>", {})["status"] == "primary_article_ambiguous"


def test_markdown_escaped_asset_href_and_inline_link_are_preserved():
    raw = b'<article xmlns:xlink="http://www.w3.org/1999/xlink"><body><p>A paragraph with an important linked citation and enough retained words for comparison.</p><table-wrap id="T"><graphic xlink:href="paper_table.webp"/></table-wrap></body></article>'
    page = {"markdown": r'A paragraph with an important [linked citation](https://example.org) and enough retained words for comparison. ![](paper\_table.webp)',
            "tables": [{"id": "T"}]}
    result = audit.jats_diagnostics(raw, page)
    assert result["unrepresented_asset_hrefs"]["count"] == 0
    assert result["paragraph_anchor_signals"]["count"] == 0


def test_jats_manifest_hash_uses_declared_primary_body_not_whole_markdown(tmp_path):
    row = captured(tmp_path)
    path = tmp_path / row["page_path"]
    page = json.loads(path.read_text())
    page.update(engine="jats", body_hash="a" * 64)
    path.write_text(json.dumps(page), encoding="utf-8")
    row["page_sha256"] = audit.hash_file(path)
    row["normalized_body_sha256"] = "a" * 64
    result = audit.audit_row(row, root=tmp_path)
    assert "normalized_body_hash_disagrees" not in result["integrity_errors"]
    assert result["body_hash_check"]["basis"] == "declared_jats_primary_body_hash"
    assert result["body_hash_check"]["independent_recomputation"] is False


def test_dropped_formula_and_source_xref_are_detected_even_when_output_link_also_disappears():
    raw = b'<article><body><p>Research prose.</p><disp-formula id="eq1"><tex-math>x=1</tex-math></disp-formula><p><xref rid="eq1">Equation 1</xref></p></body></article>'
    result = audit.jats_diagnostics(raw, {"markdown": "Research prose."})
    assert {"kind": "disp-formula", "id": "eq1"} in result["missing_structural_ids"]["examples"]
    assert result["source_body_xref_callouts_not_in_markdown_links"]["examples"] == ["eq1"]


def test_malformed_counter_field_cannot_abort_all_row_coverage(tmp_path):
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_text(json.dumps({"id": "bad-shape", "status": ["success"]}) + "\n" + json.dumps({"id": "later", "status": "failed"}) + "\n")
    result = audit.audit_manifest(manifest, root=tmp_path)
    assert result["summary"]["rows"] == 2
    assert "manifest_field_status_not_string" in result["rows"][0]["integrity_errors"]
    assert result["rows"][1]["id"] == "later"


def test_arxiv_url_id_and_pdf_version_normalize_without_lookalike_host():
    values = audit.identities({"source_identifiers": {"arxiv": "https://arxiv.org/abs/2301.01234v2"},
                               "canonical_url": "https://arxiv.org/pdf/2301.01234v2.pdf"}, {})
    assert values["arxiv_base"] == {"2301.01234"}
    assert audit.arxiv_base("https://notarxiv.org/pdf/2301.01234v2") is None


def test_math_less_than_does_not_consume_following_prose_during_comparison():
    output = 'Results had p < 0.05.\n\nBecause the analytic sample was carefully defined it remains present. <a href="#ref">Reference</a>'
    assert 'because the analytic sample was carefully defined' in audit.words(output)
    assert 'reference' in audit.words(output)


def test_pdf_page_tree_and_missing_markers_do_not_claim_visual_certification():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_blank_page(width=100, height=100)
    stream = BytesIO()
    writer.write(stream)
    result = audit.pdf_diagnostics(stream.getvalue(), {"markdown": "## Page 1\n\nSome text.", "page_count": 2})
    assert result["source_page_tree_count"] == 2 and result["missing_page_markers"] == [2]
    assert result["visual_certification"] is False and result["text_extraction_rerun"] is False


def test_source_unit_and_hidden_note_checks_remain_review_signals():
    raw = b'<html><body><main><div data-book-content="true" id="intro" class="introduction"><p>Introduction.</p><img src="figure.png"></div></main></body></html>'
    result = audit.html_diagnostics(raw, {"markdown": "Introduction.", "source_unit": {"scope": "single_source_page"}},
                                    "https://openstax.org/books/example/pages/1-introduction")
    assert result["openstax"]["raw_source_page_id"] == "intro"
    assert result["openstax"]["chapter_completeness_certified"] is False
    note_raw = b'<body><p>Prose.</p><div id="note1" style="display:none">A long hidden note that belongs to this source article and was omitted.</div></body>'
    result = audit.html_diagnostics(note_raw, {"markdown": "Prose."}, "https://www.korean.go.kr/nkview/nklife/2001_1/article.html")
    assert result["nikl"]["hidden_note_anchor_signals"]["count"] == 1


def test_archive_readonly_comparison_is_separate_from_capture_integrity(tmp_path):
    row = captured(tmp_path)
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_text(json.dumps(row) + "\n", encoding="utf-8")
    db = tmp_path / "archive.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE archive_pages (url TEXT, payload TEXT, markdown TEXT)")
        payload = {"title": "New revision", "markdown": "Newly reparsed text."}
        connection.execute("INSERT INTO archive_pages VALUES (?,?,?)", (row["canonical_url"], json.dumps(payload), payload["markdown"]))
    before = db.read_bytes()
    report = audit.audit_manifest(manifest, root=tmp_path, archive_db=db)
    assert report["rows"][0]["integrity_errors"] == []
    assert report["rows"][0]["archive_roundtrip"]["status"] == "stored_revision_differs_review"
    assert report["archive_scope"]["status"] == "readonly_transaction_snapshot"
    assert db.read_bytes() == before


def test_nested_replay_lineage_and_documented_loss_are_not_new_output_corruption(tmp_path):
    row, _ = replayed(tmp_path)
    row["historical_artifacts"]["original_parser_bytes"] = {"status": "historical_first_event_bytes_lost",
                                                            "original_page_path": "lost.json", "original_page_sha256": "0" * 64}
    result = audit.audit_row(row, root=tmp_path)
    assert result["integrity_errors"] == []
    assert "replay_lineage_incomplete" not in result["provenance_gaps"]
    assert result["historical_artifact_checks"]["original_parser_bytes"]["known_loss_is_historical"] is True
    assert result["historical_artifact_checks"]["page"]["matches_replay_observation"] is True
    assert result["literal_identity_check"]["matches"] is True
    assert result["body_hash_check"]["basis"] == "independent_exact_utf8_markdown"


def test_rejected_replay_has_no_current_output_or_inherited_body_identity(tmp_path):
    row, _ = replayed(tmp_path, retained=False)
    row.update(status="failed", reparse_status="rejected", fulltext_eligible=False,
               page_path=None, text_path=None, page_sha256=None, text_sha256=None)
    result = audit.audit_row(row, root=tmp_path)
    assert result["integrity_errors"] == []
    assert result["output_state"] == "replay_rejected_no_output_expected"
    keys = audit.identities(row, result)
    assert "manifest_body_sha256" not in keys and "literal_utf8_markdown_sha256" not in keys
    assert audit.archive_compare(None, row, {})["status"] == "not_expected_by_retained_archive_policy"


def test_nfkc_math_collision_is_distinct_from_exact_literal_identity(tmp_path):
    rows = [replayed(tmp_path, "superscript", "x² = 4")[0], replayed(tmp_path, "ordinary", "x2 = 4")[0]]
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    result = audit.audit_manifest(manifest, root=tmp_path)
    assert result["summary"]["literal_hash_checks"] == 2
    assert result["summary"]["literal_hash_mismatch_rows"] == 0
    assert result["literal_identity_diagnostics"]["exact_text_match_groups"] == []
    collisions = result["literal_identity_diagnostics"]["lossy_NFKC_collision_groups"]
    assert len(collisions) == 1 and collisions[0]["distinct_literal_body_hashes"] == 2
    assert collisions[0]["classification"] == "lossy_NFKC_whitespace_match_not_identity"
    assert result["literal_identity_diagnostics"]["automatic_merge_performed"] is False


def test_replay_hash_and_capture_identity_are_both_checked(tmp_path):
    row, page = replayed(tmp_path)
    row["literal_body_sha256"] = "0" * 64
    page["capture_id"] = "another-capture"
    path = tmp_path / row["page_path"]
    path.write_text(json.dumps(page), encoding="utf-8")
    row["page_sha256"] = audit.hash_file(path)
    result = audit.audit_row(row, root=tmp_path)
    assert "literal_utf8_body_hash_disagrees" in result["integrity_errors"]
    assert "replay_page_capture_link_disagrees" in result["integrity_errors"]


def test_staging_archive_checks_exact_capture_and_expected_retained_set(tmp_path):
    row, page = replayed(tmp_path)
    excluded, _ = replayed(tmp_path, "excluded", retained=False)
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_text(json.dumps(row) + "\n" + json.dumps(excluded) + "\n", encoding="utf-8")
    db = tmp_path / "reviewed-archive.sqlite"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE archive_pages (url TEXT, payload TEXT, markdown TEXT)")
        wrong = dict(page, capture_id="another-capture")
        connection.execute("INSERT INTO archive_pages VALUES (?,?,?)", (page["url"], json.dumps(wrong), wrong["markdown"]))
    result = audit.audit_manifest(manifest, root=tmp_path, archive_db=db)
    assert result["rows"][0]["archive_roundtrip"]["status"] == "retained_payload_mismatch"
    assert result["rows"][1]["archive_roundtrip"]["status"] == "not_expected_by_retained_archive_policy"
    counts = result["archive_scope"]["retained_set_comparison"]
    assert counts["missing_expected_capture_ids"]["examples"] == ["one"]
    assert counts["unexpected_capture_ids"]["examples"] == ["another-capture"]


def test_final_summary_and_expected_manifest_anchor_are_required_before_replay_audit(tmp_path):
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text('{}\n', encoding="utf-8")
    (tmp_path / "run-inputs.json").write_text('{}', encoding="utf-8")
    with pytest.raises(ValueError, match="partial"):
        audit.completion_anchor(manifest)
    (tmp_path / "summary.json").write_text(json.dumps({"manifest_sha256": audit.hash_file(manifest), "rows": 1}), encoding="utf-8")
    assert audit.completion_anchor(manifest)["rows"] == 1
    with pytest.raises(ValueError, match="supplied anchor"):
        audit.audit_manifest(manifest, root=tmp_path, expected_sha256="0" * 64)


def test_staging_archive_different_retrievable_markdown_column_cannot_pass(tmp_path):
    row, page = replayed(tmp_path)
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE archive_pages (url TEXT, payload TEXT, markdown TEXT)")
        connection.execute("INSERT INTO archive_pages VALUES (?,?,?)", (page["url"], json.dumps(page), "Corrupt retrieval column."))
        result = audit.archive_compare(connection, row, page)
    assert result["status"] == "retained_payload_mismatch"
    assert result["markdown_column_matches_payload"] is False


def test_unavailable_archive_denominator_and_missing_historical_bytes_remain_explicit(tmp_path):
    row, _ = replayed(tmp_path)
    (tmp_path / row["historical_artifacts"]["page"]["path"]).unlink()
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_text(json.dumps(row) + "\n", encoding="utf-8")
    result = audit.audit_manifest(manifest, root=tmp_path, archive_db=tmp_path / "not-created.sqlite")
    assert result["summary"]["historical_artifacts_changed_since_replay"] == 1
    assert result["summary"]["expected_retained_archive_rows"] == 1
    assert result["archive_scope"]["retained_set_comparison"]["status"] == "not_checked_archive_unavailable"
