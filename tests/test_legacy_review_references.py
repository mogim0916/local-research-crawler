"""Reopen synthetic archived reviews under a path-free registry."""

from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

from local_crawler import review_registry
from local_crawler.archive import Archive
from local_crawler.corpus_review_overlay import (
    _canonical_json_sha256 as digest,
    attach_reviewed_extraction_findings as attach,
)
from scripts.project_review_registry import check_privacy, project
from test_packaged_registry_privacy import _synthetic_review


def _project(source):
    return json.loads(project(json.dumps(source).encode()))


@pytest.fixture
def reviews():
    page, original = _synthetic_review()
    return page, original, _project(original)


@pytest.mark.parametrize(("old_table", "new_table"), [(False, False), (False, True), (True, True)])
def test_reopening_old_payload_matches_fresh_view_and_never_mutates_input(
    monkeypatch, reviews, old_table, new_table
):
    page, original, public = reviews
    stored = attach(page if old_table else page | {"tables": []}, original)
    # A saved JSON payload need not preserve the registry's key order.
    reopened = json.loads(json.dumps(stored, sort_keys=True))
    if new_table:
        reopened["tables"] = page["tables"]
    before = deepcopy((reopened, original, public))
    monkeypatch.setattr(review_registry, "_evidence", lambda: public)
    result = review_registry.annotate_reviewed_page(reopened)
    assert result == attach(page if new_table else page | {"tables": []}, public)
    assert review_registry.annotate_reviewed_page(result) == result
    assert (reopened, original, public) == before
    assert not result["full_text"] and not result["quality"]["body_usable"]
    check_privacy(result["quality"])


def test_mixed_generations_collapse_only_identical_registry_records(reviews):
    page, original, public = reviews
    old = attach(page, original)
    fresh = attach(page, public)
    old_annotation, old_hold = original["decisions"]
    new_annotation, new_hold = public["decisions"]
    (old_history,) = old["quality"]["resolved_extraction_findings"]
    (new_history,) = fresh["quality"]["resolved_extraction_findings"]
    custom = {"reason": old_annotation["reason"], "note": "Check another table."}
    unrelated_history = {"note": "Do not remove."}
    old["quality"].update(
        reviewed_extraction_findings=[
            custom,
            old_hold,
            new_hold,
            old_annotation,
            new_annotation,
            custom,
        ],
        resolved_extraction_findings=[new_history, unrelated_history, old_history],
        body_usable_reasons=["user hold", "reviewed_extraction_hold"],
        body_text_usable=False,
    )
    old["warnings"] += [custom["reason"], "user warning"]
    before = deepcopy(old)
    result = attach(old, public)
    quality = result["quality"]
    assert quality["reviewed_extraction_findings"] == [custom, new_hold, custom]
    assert quality["resolved_extraction_findings"] == [new_history, unrelated_history]
    assert quality["body_usable_reasons"] == old["quality"]["body_usable_reasons"]
    assert not quality["body_text_usable"] and not quality["body_usable"]
    assert result["warnings"] == old["warnings"]
    assert old == before and attach(result, public) == result


@pytest.mark.parametrize(
    "change",
    [
        "missing_path",
        "different_path",
        "missing_artifact",
        "capture_id",
        "page_sha256",
        "markdown_sha256",
        "raw_sha256",
        "evidence",
        "user_note",
    ],
)
def test_near_match_never_retires_or_rewrites_a_saved_finding(reviews, change):
    page, original, public = reviews
    saved = attach(page | {"tables": []}, original) | {"tables": page["tables"]}
    altered = deepcopy(original["decisions"][0])
    if change == "missing_path":
        del altered["page_path"]
    elif change == "different_path":
        altered["evidence"]["page_path"] = "different-reference"
    elif change == "missing_artifact":
        del altered["evidence"]["observations"][0]["artifact"]
    elif change == "evidence":
        altered["evidence"]["source_url"] += "/elsewhere"
    else:
        altered[change] = "d" * 64
    saved["quality"]["reviewed_extraction_findings"][0] = altered
    before = deepcopy(saved)
    result = attach(saved, public)
    assert result["quality"]["reviewed_extraction_findings"] == [altered, public["decisions"][1]]
    assert altered["reason"] in result["warnings"]
    assert saved == before and attach(result, public) == result


@pytest.mark.parametrize("change", ["annotation", "resolution", "annotation_sha256", "wrapper"])
def test_only_complete_known_resolution_history_is_projected(reviews, change):
    page, original, public = reviews
    saved = deepcopy(attach(page, original))
    (entry,) = saved["quality"]["resolved_extraction_findings"]
    if change == "annotation":
        del entry["annotation"]["evidence"]["text_path"]
    elif change == "resolution":
        entry["resolution"]["field_sha256"] = "c" * 64
    elif change == "annotation_sha256":
        entry["resolution"]["annotation_sha256"] = digest(public["decisions"][0])
    else:
        entry["note"] = "Keep this user record."
    before = deepcopy(saved)
    result = attach(saved, public)
    expected = attach(page, public)["quality"]["resolved_extraction_findings"]
    assert result["quality"]["resolved_extraction_findings"] == [entry, *expected]
    assert saved == before and attach(result, public) == result


def test_reopening_retains_url_body_raw_and_required_page_checks():
    page, original = _synthetic_review()
    for item in original["decisions"]:
        item["require_page_sha256"] = True
    annotation = original["decisions"][0]
    original["annotation_resolutions"][0]["annotation_sha256"] = digest(annotation)
    public = _project(original)
    page_hash = annotation["page_sha256"]
    raw = annotation["raw_sha256"]
    saved = attach(page, original, raw_sha256=raw, page_sha256=page_hash)
    assert attach(saved, public) == saved
    assert attach(saved, public, page_sha256="9" * 64) == saved
    assert attach(saved, public, page_sha256=page_hash, raw_sha256="9" * 64) == saved
    for changed in (saved | {"url": page["url"] + "/new"}, saved | {"markdown": "changed"}):
        assert attach(changed, public, raw_sha256=raw, page_sha256=page_hash) == changed
    redirected = saved | {"url": page["url"] + "/old", "final_url": page["url"]}
    result = attach(redirected, public, raw_sha256=raw, page_sha256=page_hash)
    check_privacy(result["quality"])
    assert result["quality"] == attach(page, public, page_sha256=page_hash)["quality"]


@pytest.mark.parametrize(
    "change",
    [{"capture_id": "other"}, {"raw_sha256": "f" * 64}, {"original": {"sha256": "f" * 64}}],
)
def test_conflicting_capture_preserves_saved_findings_and_cannot_resolve(reviews, change):
    page, original, public = reviews
    saved = attach(page | {"tables": []}, original) | {"tables": page["tables"]} | change
    result = attach(saved, public, raw_sha256=original["decisions"][0]["raw_sha256"])
    assert result["quality"]["reviewed_extraction_findings"] == original["decisions"]
    assert "resolved_extraction_findings" not in result["quality"]
    assert result["warnings"] == saved["warnings"]
    assert not result["quality"]["body_usable"]


def test_table_regression_keeps_history_and_reactivates_warning(reviews):
    page, original, public = reviews
    migrated = attach(attach(page, original), public)
    reverted = attach(migrated | {"tables": []}, public)
    assert (
        reverted["quality"]["resolved_extraction_findings"]
        == (attach(page, public)["quality"]["resolved_extraction_findings"])
    )
    assert reverted["quality"]["reviewed_extraction_findings"] == list(
        reversed(public["decisions"])
    )
    assert public["decisions"][0]["reason"] in reverted["warnings"]
    assert attach(reverted | {"tables": page["tables"]}, public) == migrated
    check_privacy(reverted["quality"])


def test_changed_public_records_cannot_inherit_a_previous_alias(reviews):
    page, original, public = reviews
    saved = attach(page, original)
    public["decisions"][1]["reason"] += " Updated review."
    public["annotation_resolutions"][0]["note"] = "Other review."
    result = attach(saved, public)
    for key in ("reviewed_extraction_findings", "resolved_extraction_findings"):
        assert (
            result["quality"][key] == saved["quality"][key] + attach(page, public)["quality"][key]
        )


def test_a_different_json_type_is_not_the_same_review_even_when_python_compares_equal():
    page, original = _synthetic_review()
    annotation = original["decisions"][0]
    annotation["require_page_sha256"] = False
    original["annotation_resolutions"][0]["annotation_sha256"] = digest(annotation)
    public = _project(original)
    saved = deepcopy(attach(page | {"tables": []}, public))
    changed = saved["quality"]["reviewed_extraction_findings"][0]
    changed["require_page_sha256"] = 0
    assert changed == public["decisions"][0] and digest(changed) != digest(public["decisions"][0])
    result = attach(saved | {"tables": page["tables"]}, public)
    assert digest(result["quality"]["reviewed_extraction_findings"][0]) == digest(changed)
    assert changed["reason"] in result["warnings"]


def test_legacy_resolution_is_never_reused_for_a_different_table(reviews):
    page, original, public = reviews
    saved = attach(page, original)
    regressed = attach(saved | {"tables": []}, public)
    assert (
        regressed["quality"]["resolved_extraction_findings"]
        == (saved["quality"]["resolved_extraction_findings"])
    )
    assert public["decisions"][0] in regressed["quality"]["reviewed_extraction_findings"]
    assert public["decisions"][0]["reason"] in regressed["warnings"]
    restored = attach(regressed | {"tables": page["tables"]}, public)
    assert restored == attach(page, public)


@pytest.mark.parametrize("proof", ["missing", "short", "ambiguous"])
def test_a_saved_record_is_not_rewritten_without_a_unique_full_hash_pair(reviews, proof):
    page, original, public = reviews
    saved = attach(page | {"tables": []}, original) | {"tables": page["tables"]}
    pairs = public["legacy_review_sha256"]["reviewed_extraction_findings"]
    annotation, hold = map(digest, public["decisions"])
    if proof == "missing":
        del pairs[annotation]
    elif proof == "short":
        pairs[annotation] = pairs[annotation][:12]
    else:
        pairs[hold] = pairs[annotation]
    result = attach(saved, public)
    assert original["decisions"][0] in result["quality"]["reviewed_extraction_findings"]
    assert original["decisions"][0]["reason"] in result["warnings"]
    assert not result["quality"]["body_usable"]


def test_archive_reads_return_independent_views_without_rewriting_the_row(
    reviews, monkeypatch, tmp_path
):
    page, original, public = reviews
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        monkeypatch.setattr(Archive, "_connect", lambda self: connection)
        archive = Archive(tmp_path / "unused.db")
        monkeypatch.setattr(review_registry, "_evidence", lambda: original)
        archive.save(page | {"engine": "fixture", "title": "Synthetic test"})
        raw = connection.execute("SELECT payload FROM archive_pages").fetchone()[0]
        assert json.loads(raw)["quality"] == attach(page, original)["quality"]
        before = digest(public)
        monkeypatch.setattr(review_registry, "_evidence", lambda: public)
        view = archive.get(page["url"], 3600)
        check_privacy(view["quality"])
        assert view["quality"] == attach(page, public)["quality"]
        view["quality"]["reviewed_extraction_findings"][0]["reason"] = "Local edit"
        view["quality"]["resolved_extraction_findings"][0]["resolution"]["note"] = "Local edit"
        assert digest(public) == before
        assert archive.get(page["url"], 3600)["quality"] == attach(page, public)["quality"]
        assert digest(
            connection.execute("SELECT payload FROM archive_pages").fetchone()[0]
        ) == digest(raw)
