"""Offline replay trust boundaries; no production corpus or network required."""
import importlib.util
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from argparse import Namespace

import pytest


spec = importlib.util.spec_from_file_location("expansion_replay", Path(__file__).parents[1] / "scripts/replay_expansion_corpus.py")
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def test_bound_federal_register_plain_text_wrapper_is_allowed_without_weakening_mime_checks():
    url = "https://www.federalregister.gov/documents/full_text/text/2025/01/07/2025-00097.txt"
    source = (
        b"<html><head><title>Federal Register, Volume 90 Issue 4 (Tuesday, January 7, 2025)</title>"
        b"</head><body><pre>\n"
        b"[Federal Register Volume 90, Number 4 (Tuesday, January 7, 2025)]\n"
        b"From the Federal Register Online via the Government Publishing Office\n"
        b"[FR Doc No: 2025-00097]\n\n"
        b"Official text with a recorded NUL control: \x00.\n"
        b"</pre></body></html>"
    )
    assert replay.sniff_content(source, "text/plain", url) == "text"
    with pytest.raises(ValueError, match="HTML bytes conflict"):
        replay.sniff_content(source, "text/plain", url.replace("2025-00097", "2025-00098"))
    with pytest.raises(ValueError, match="HTML bytes conflict"):
        replay.sniff_content(source, "text/plain", "https://www.federalregister.gov/unrelated.txt")
    with pytest.raises(ValueError, match="HTML bytes conflict"):
        replay.sniff_content(source, "text/plain", url.replace("www.federalregister.gov", "example.org"))


def test_world_bank_invalid_utf8_requires_observed_bom_and_official_rendition_path():
    url = "https://documents1.worldbank.org/curated/en/123/txt/report.txt"
    source = b"Official text with a source byte error \xff."
    assert replay.sniff_content(b"\xef\xbb\xbf" + source, "text/plain; charset=utf-8", url) == "text"
    with pytest.raises(UnicodeDecodeError):
        replay.sniff_content(source, "text/plain", url)
    with pytest.raises(UnicodeDecodeError):
        replay.sniff_content(b"\xef\xbb\xbf" + source, "text/plain", url.replace("/txt/", "/pdf/"))
    with pytest.raises(ValueError, match="Unknown captured content"):
        replay.sniff_content(b"\xef\xbb\xbf" + source + b"\x00", "text/plain", url)


_FR_FRAGMENT_URL = "https://www.federalregister.gov/documents/full_text/html/2025/01/15/2025-00636.html"
_FR_FRAGMENT = (
    b'\n  <div class="preamble"><h6 class="agency">Department</h6><p>Official body.</p></div>'
    b'<div class="end-matter"><p class="frdoc"><a href="/d/2025-00636">FR Doc. 2025-00636</a>'
    b' Filed 1-14-25; 8:45 am</p></div>'
)


def test_federal_register_fragment_requires_existing_production_identity_match():
    assert replay.sniff_content(_FR_FRAGMENT, "text/html", _FR_FRAGMENT_URL) == "html"
    controls = [
        (_FR_FRAGMENT, _FR_FRAGMENT_URL.replace("2025-00636.html", "2025-00637.html")),
        (_FR_FRAGMENT, _FR_FRAGMENT_URL.replace("www.federalregister.gov", "federalregister.gov.example")),
        (_FR_FRAGMENT, _FR_FRAGMENT_URL.replace("https://", "https://user@")),
        (_FR_FRAGMENT, _FR_FRAGMENT_URL.replace("gov/", "gov:444/")),
        (_FR_FRAGMENT, _FR_FRAGMENT_URL.replace("/html/", "/text/")),
        (_FR_FRAGMENT, _FR_FRAGMENT_URL + "?alternate=1"),
        (_FR_FRAGMENT.replace(b'/d/2025-00636', b'/d/2025-00637'), _FR_FRAGMENT_URL),
        (_FR_FRAGMENT.replace(b'class="preamble"', b'class="metadata"'), _FR_FRAGMENT_URL),
        (_FR_FRAGMENT.split(b'<div class="end-matter">')[0], _FR_FRAGMENT_URL),
        (_FR_FRAGMENT + b"\x00", _FR_FRAGMENT_URL),
        (_FR_FRAGMENT + b"\xff", _FR_FRAGMENT_URL),
    ]
    for content, url in controls:
        with pytest.raises(ValueError, match="Unknown captured content"):
            replay.sniff_content(content, "text/html", url)
    with pytest.raises(ValueError, match="Unknown captured content"):
        replay.sniff_content(_FR_FRAGMENT, "application/xml", _FR_FRAGMENT_URL)
    assert replay.sniff_content(_FR_FRAGMENT, "text/plain", _FR_FRAGMENT_URL) == "text"


def test_hash_and_duplicate_capture_rejected(tmp_path):
    path = tmp_path / "input.jsonl"
    path.write_text('{"id":"one"}\n{"id":"one"}\n')
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        replay.load_inputs([(path, "0" * 64)])
    with pytest.raises(ValueError, match="duplicate capture"):
        replay.load_inputs([(path, replay.digest(path.read_bytes()))])


@pytest.mark.parametrize("content,mime", [(b'\x00\x01binary', 'text/html'),
                                         (b'{"metadata":"abstract"}', 'text/html'),
                                         (b'{"metadata":"abstract"}', 'text/plain'),
                                         (b'<html>error</html>', 'application/pdf')])
def test_unknown_content_cannot_be_html(content, mime):
    with pytest.raises(ValueError):
        replay.sniff_content(content, mime)


def test_offline_guard_blocks_socket():
    with replay.network_disabled(), socket.socket() as connection:
        with pytest.raises(RuntimeError, match="Network access forbidden"):
            connection.connect(("127.0.0.1", 1))


def test_old_parser_loss_does_not_mean_raw_loss(tmp_path):
    raw = tmp_path / "raw"
    raw.write_bytes(b"captured")
    row = {"id": "one", "raw_path": str(raw), "raw_sha256": replay.digest(raw.read_bytes())}
    lineage = replay.artifact_lineage(row, {"duplicate_event_ids": ["one"]})
    assert lineage["raw"]["status"] == "verified"
    assert lineage["original_parser_bytes"]["status"] == "historical_first_event_bytes_lost"


def test_evidence_sidecar_hash_rejected(tmp_path):
    report = tmp_path / "report.json"
    report.write_text("{}")
    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps({"evidence": {"report": str(report), "report_sha256": "0" * 64}}))
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        replay.evidence_inventory([(evidence, replay.digest(evidence.read_bytes()))])


@pytest.fixture
def sibling_report_paths(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    issuer = workspace / "review" / "decision.json"
    issuer.parent.mkdir(parents=True)
    report = issuer.with_name("impact-report.json")
    report.write_text('{"capture_matches": true}', encoding="utf-8")
    report_hash = replay.digest(report.read_bytes())
    monkeypatch.setattr(replay, "ROOT", workspace)
    return workspace, issuer, report, report_hash


def test_evidence_top_level_report_basename_with_exact_hash_resolves_beside_issuer(sibling_report_paths):
    workspace, issuer, report, report_hash = sibling_report_paths
    payload = {"report": report.name, "report_sha256": report_hash}
    issuer.write_text(json.dumps(payload), encoding="utf-8")
    issuer_hash = replay.digest(issuer.read_bytes())
    docs, inventory = replay.evidence_inventory([(issuer, issuer_hash)])
    assert docs == [payload]
    assert inventory == {str(issuer.resolve()): issuer_hash, str(report.resolve()): report_hash}
    assert not (workspace / report.name).exists()


@pytest.mark.parametrize("location", ["issuer-sibling", "existing-project-root"])
def test_evidence_report_basename_never_ignores_expected_hash(sibling_report_paths, location):
    workspace, issuer, report, report_hash = sibling_report_paths
    wrong = report if location == "issuer-sibling" else workspace / report.name
    wrong.write_text('{"capture_matches": false}', encoding="utf-8")
    issuer.write_text(json.dumps({"report": report.name, "report_sha256": report_hash}), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        replay.evidence_inventory([(issuer, replay.digest(issuer.read_bytes()))])


@pytest.mark.parametrize("reference", ["nested-report", "raw-artifact"])
def test_other_evidence_base_names_keep_existing_root_resolution(sibling_report_paths, reference):
    _, issuer, report, report_hash = sibling_report_paths
    payload = ({"evidence": {"report": report.name, "report_sha256": report_hash}} if reference == "nested-report"
               else {"raw_path": report.name, "raw_sha256": report_hash})
    issuer.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        replay.evidence_inventory([(issuer, replay.digest(issuer.read_bytes()))])


def test_evidence_sibling_report_must_stay_in_issuer_directory(sibling_report_paths, monkeypatch):
    workspace, issuer, report, report_hash = sibling_report_paths
    outside = workspace / "outside" / report.name
    outside.parent.mkdir()
    outside.write_bytes(report.read_bytes())
    issuer.write_text(json.dumps({"report": report.name, "report_sha256": report_hash}), encoding="utf-8")
    original_resolve = Path.resolve

    def resolve_redirect(path, *args, **kwargs):
        if path == report:
            return outside
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_redirect)
    with pytest.raises(ValueError, match="escaped its evidence directory"):
        replay.evidence_inventory([(issuer, replay.digest(issuer.read_bytes()))])


def test_promotion_requires_reviewed_retained_record():
    rows = [{"status": "success", "fulltext_eligible": True, "retained_work_representative": False},
            {"status": "success", "fulltext_eligible": False, "retained_work_representative": True}]
    assert list(replay.promotion_candidates(rows)) == []


def test_original_timestamp_must_be_aware():
    with pytest.raises(ValueError, match="timezone"):
        replay.acquisition_epoch("2026-11-30T01:00:00")


def test_strong_duplicate_transitive_newest_retained():
    common = {"status": "success", "fulltext_eligible": True, "raw_sha256": "a" * 64}
    rows = [common | {"id": "a", "fetched_at": "2026-11-30T01:00:00Z", "work_id": "one"},
            common | {"id": "b", "fetched_at": "2026-11-30T02:00:00Z", "work_id": "one", "canonical_url": "https://example.org/x"},
            common | {"id": "c", "fetched_at": "2026-11-30T03:00:00Z", "canonical_url": "https://example.org/x"}]
    audit = replay.summarize_work_families(rows, {}, replay_identity=True)
    assert audit["retained_capture_ids"] == ["c"]
    assert set(audit["suppressed_capture_ids"]) == {"a", "b"}
    assert all(r["fulltext_eligible"] for r in rows)


def test_historical_missing_and_failed_target_gate():
    eligible = {"status": "success", "fulltext_eligible": True}
    rows = [eligible | {"id": "absent", "original_extraction_lineage": {"exclusion_reason": "duplicate_main_text", "duplicate_of": "outside"}},
            eligible | {"id": "alternative", "original_extraction_lineage": {"exclusion_reason": "duplicate_main_text", "duplicate_of": "failed"}},
            {"id": "failed", "status": "failed", "fulltext_eligible": False},
            eligible | {"id": "previous_hold", "original_extraction_lineage": {
                "exclusion_reason": "historical_duplicate_not_revalidated", "duplicate_of": "outside"}}]
    derived, audit = replay.historical_duplicate_gate(rows)
    assert derived[0]["fulltext_eligible"] is False
    assert derived[1]["fulltext_eligible"] is True
    assert derived[3]["fulltext_eligible"] is False
    assert audit["eligible_fallback_relationships"][0]["capture_id"] == "alternative"


def test_prepare_baseline_exact_namespaced_join(tmp_path):
    original, inventory, output = [tmp_path / name for name in ("original.json", "inventory.jsonl", "frozen.jsonl")]
    raw_hash = "a" * 64
    original.write_text(json.dumps({"samples": [{"id": "one", "raw_sha256": raw_hash, "content_type": "application/pdf", "fetched_at": "2026-11-30T01:00:00Z"}]}))
    inventory.write_text(json.dumps({"id": "baseline:one", "raw_sha256": raw_hash, "discipline": "mathematics"}) + "\n")
    def pair(p):
        return [p, replay.digest(p.read_bytes())]
    meta = replay.prepare_baseline(pair(inventory), pair(original), output)
    row = json.loads(output.read_text())
    assert row["id"] == "baseline:one" and row["source_capture_id"] == "one"
    assert row["content_type"] == "application/pdf" and row["discipline"] == "mathematics"
    assert meta["raw_hash_join_verified"] == 1
    original.write_text(json.dumps({"samples": [{"id": "one", "raw_sha256": "b" * 64}]}))
    with pytest.raises(ValueError, match="raw SHA mismatch"):
        replay.prepare_baseline(pair(inventory), pair(original), tmp_path / "invalid.jsonl")


def test_import_dry_run_backup_and_newer_live_guard(tmp_path):
    raw, text, page_path = (tmp_path / name for name in ("raw", "text.md", "page.json"))
    raw.write_bytes(b"source")
    text.write_bytes(b"original body")
    page = {"url": "https://example.org/a", "title": "Title", "markdown": "original body", "engine": "test",
            "capture_id": "one", "raw_sha256": replay.digest(raw.read_bytes())}
    replay.write_json(page_path, page)
    row = {"id": "one", "status": "success", "fulltext_eligible": True, "retained_work_representative": True,
           "fetched_at": "2026-11-30T01:00:00Z", "page_path": str(page_path), "page_sha256": replay.digest(page_path.read_bytes()),
           "raw_path": str(raw), "raw_sha256": replay.digest(raw.read_bytes()),
           "text_path": str(text), "text_sha256": replay.digest(text.read_bytes())}
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text(json.dumps(row) + "\n")
    expected = replay.digest(manifest.read_bytes())
    archive_path = tmp_path / "archive.sqlite"
    dry = replay.import_reviewed(manifest, expected, archive_path)
    assert dry["eligible_candidates"] == 1 and not archive_path.exists()
    with pytest.raises(ValueError, match="approved manifest"):
        replay.import_reviewed(manifest, expected, archive_path, apply=True)
    applied = replay.import_reviewed(manifest, expected, archive_path, apply=True, approved=expected)
    assert applied["saved_capture_ids"] == ["one"]
    stamp = replay.acquisition_epoch(row["fetched_at"])
    with sqlite3.connect(archive_path) as connection:
        assert connection.execute("SELECT fetched_at FROM archive_pages").fetchone()[0] == stamp
    archive = replay.Archive(archive_path)
    archive.save(page | {"markdown": "newer live body"}, fetched_at=stamp + 60)
    applied = replay.import_reviewed(manifest, expected, archive_path, apply=True, approved=expected)
    assert applied["atomic_newer_skips"] == ["one"]
    assert Path(applied["backup_path"]).is_file()
    assert archive.search("newer live")
    with sqlite3.connect(applied["backup_path"]) as connection:
        assert connection.execute("SELECT markdown FROM archive_pages").fetchone()[0] == "newer live body"


def test_import_legacy_clock_cas_requires_verified_historical_body(tmp_path):
    raw = tmp_path / "raw"
    raw.write_bytes(b"same acquisition")
    fetched_at = "2026-11-30T01:00:00Z"
    stamp = replay.acquisition_epoch(fetched_at)
    old = {"url": "https://example.org/legacy", "title": "Title", "markdown": "old parser body", "engine": "test",
           "capture_id": "one", "raw_sha256": replay.digest(raw.read_bytes()), "fetched_at": fetched_at}
    historical = tmp_path / "historical.json"
    replay.write_json(historical, old)
    corrected = old | {"markdown": "corrected parser body"}
    page_path, text, manifest = [tmp_path / name for name in ("page.json", "text.md", "manifest.jsonl")]
    replay.write_json(page_path, corrected)
    text.write_bytes(corrected["markdown"].encode())
    row = {"id": "one", "status": "success", "fulltext_eligible": True, "retained_work_representative": True,
           "fetched_at": fetched_at, "raw_path": str(raw), "raw_sha256": replay.digest(raw.read_bytes()),
           "page_path": str(page_path), "page_sha256": replay.digest(page_path.read_bytes()),
           "text_path": str(text), "text_sha256": replay.digest(text.read_bytes()),
           "historical_artifacts": {"page": {"path": str(historical), "status": "verified",
                                               "recorded_sha256": replay.digest(historical.read_bytes())}}}
    manifest.write_text(json.dumps(row) + "\n")
    expected = replay.digest(manifest.read_bytes())
    archive_path = tmp_path / "archive.sqlite"
    archive = replay.Archive(archive_path)
    archive.save(old, fetched_at=stamp + .01)
    dry = replay.import_reviewed(manifest, expected, archive_path)
    assert dry["capture_same_legacy_save_clock"] == ["one"]
    result = replay.import_reviewed(manifest, expected, archive_path, apply=True, approved=expected)
    assert result["saved_capture_ids"] == ["one"]
    assert archive.search("corrected parser")
    archive.save(old | {"markdown": "different unverified historical body"}, fetched_at=stamp + .01)
    dry = replay.import_reviewed(manifest, expected, archive_path)
    assert dry["capture_same_legacy_save_clock"] == []
    assert dry["newer_live_capture_ids_skipped"] == ["one"]


@pytest.mark.parametrize("conflict", [True, False])
def test_identity_gate_holds_conflicting_components_and_url_collisions(tmp_path, conflict):
    rows = []
    for capture in ("a", "b", "c"):
        path = tmp_path / (capture + ".json")
        url = "https://example.org/shared" if not conflict else "https://example.org/" + capture
        replay.write_json(path, {"url": url})
        rows.append({"id": capture, "status": "success", "fulltext_eligible": True,
                     "page_path": str(path), "page_sha256": replay.digest(path.read_bytes())})
    families = {"retained_capture_ids": ["b", "c"],
                "matched_relationships": [{"relationship": "same_doi", "left_capture_id": "a", "right_capture_id": "b"}],
                "pending_relationships": [{"status": "conflicting_doi_assertions", "capture_ids": ["a", "c"]}] if conflict else []}
    derived, audit = replay.promotion_identity_gate(rows, families)
    assert audit["promotable_work_representative_count"] == 0
    assert not any(r["retained_work_representative"] for r in derived)
    if conflict:
        assert audit["pending_capture_ids"] == ["a", "b", "c"]
    else:
        assert audit["reasons"][0]["status"] == "url_key_collision"


@pytest.mark.asyncio
async def test_parser_worker_kills_deadline_then_restarts_with_real_offline_parser(tmp_path, monkeypatch):
    revision = replay.digest(json.dumps(replay.code_inventory(), sort_keys=True).encode())
    manager = replay.BoundedParserWorker(tmp_path, revision, timeout=.05)
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    with monkeypatch.context() as patcher:
        patcher.setattr(manager, "start", lambda: setattr(manager, "process", process))
        with pytest.raises(TimeoutError, match="worker terminated"):
            await manager.scrape({"id": "deadline"})
    assert process.poll() is not None and manager.process is None
    raw = tmp_path / "raw.html"
    content = '<html><head><meta charset="utf-8"><title>오프라인 수학 α²</title></head><body><main><p>' + '재희의 수학 α² ≥ β + 1. Preserved source body.\u00a0' * 100 + '</p></main></body></html>'
    raw.write_bytes(content.encode("utf-8"))
    source = {"id": "real", "original_url": "https://example.org/offline", "raw_path": str(raw),
              "raw_sha256": replay.digest(raw.read_bytes()), "content_type": "text/html", "note": "한글과 α² ≥ β"}
    manager.timeout = 45
    try:
        page = await manager.scrape(source)
        assert "Preserved source body" in page["markdown"]
        assert "재희의 수학 α² ≥ β" in page["markdown"]
        assert (tmp_path / "parser-scratch.sqlite").is_file()
    finally:
        manager.close()


@pytest.mark.asyncio
async def test_partial_replay_reuses_exact_outputs_and_rebuilds_entire_reviewed_archive(tmp_path, monkeypatch):
    old_code = b"historical parser bytes"
    old_copy = tmp_path / "old-code-copy"
    old_copy.write_bytes(old_code)
    inventory = {"removed_historical_helper.py": replay.digest(old_code)}
    old_revision = replay.digest(json.dumps(inventory, sort_keys=True).encode())
    parent = {"code": inventory, "code_revision_sha256": old_revision,
              "preserved_provenance": [{"source": "removed_historical_helper.py", "sha256": replay.digest(old_code), "preserved_path": str(old_copy)}]}
    parent_path = tmp_path / "run-inputs.json"
    replay.write_json(parent_path, parent)
    rows, before = [], {}
    for capture in ("a", "b"):
        raw, page_path, text = [tmp_path / (capture + suffix) for suffix in (".raw", ".json", ".md")]
        raw.write_bytes(("captured source " + capture).encode())
        markdown = ("Substantive original body " + capture + ". ") * 100
        page = {"url": "https://example.org/" + capture, "final_url": "https://example.org/" + capture,
                "title": "Article " + capture, "markdown": markdown, "engine": "trafilatura",
                "capture_id": capture, "raw_sha256": replay.digest(raw.read_bytes()),
                "fetched_at": "2026-11-30T01:00:00Z", "extraction_revision_sha256": old_revision}
        replay.write_json(page_path, page)
        text.write_bytes(markdown.encode())
        row = {"id": capture, "status": "success", "fulltext_eligible": True, "original_url": page["url"],
               "raw_path": str(raw), "raw_sha256": page["raw_sha256"], "page_path": str(page_path),
               "page_sha256": replay.digest(page_path.read_bytes()), "text_path": str(text),
               "text_sha256": replay.digest(text.read_bytes()), "literal_body_sha256": replay.digest(text.read_bytes()),
               "fetched_at": page["fetched_at"], "content_type": "text/html", "content_role": "main_text",
               "replay_parser_revision_sha256": old_revision, "reprocessed_at": "2026-11-30T02:00:00Z"}
        rows.append(row)
        for path in (raw, page_path, text):
            before[path] = path.read_bytes()
    rows.append({"id": "failed", "status": "failed", "fulltext_eligible": False, "error": "No raw"})
    base = tmp_path / "base.jsonl"
    base.write_text("".join(json.dumps(r) + "\n" for r in rows))
    selection = tmp_path / "selection.json"
    replay.write_json(selection, {"schema_version": "expansion-partial-replay-selection-1",
                      "base_manifest_sha256": replay.digest(base.read_bytes()), "captures": [
                          {"capture_id": "b", "raw_sha256": rows[1]["raw_sha256"], "reason": "Parser fix"}]})
    review = tmp_path / "review.json"
    replay.write_json(review, {"schema_version": "expansion-corpus-review-decisions-1", "decisions": [{
        "capture_id": "a", "raw_sha256": rows[0]["raw_sha256"], "markdown_sha256": rows[0]["text_sha256"],
        "page_sha256": "f" * 64, "applies_to": "literal_markdown", "decision": "hold_extraction",
        "reason": "Same defective body despite metadata changes", "evidence": {"basis": "Original comparison"}}]})
    work, incident = tmp_path / "work.json", tmp_path / "incident.json"
    replay.write_json(work, {"schema_version": "expansion-work-evidence-1"})
    replay.write_json(incident, {})
    calls = []

    async def parse_selected(worker, source):
        calls.append(source["id"])
        return {"url": source["original_url"], "final_url": source["original_url"], "title": "Repaired b",
                "markdown": "Repaired complete source body. " * 100, "engine": "trafilatura"}

    monkeypatch.setattr(replay.BoundedParserWorker, "scrape", parse_selected)

    def pair(path):
        return [str(path), replay.digest(path.read_bytes())]

    completion = tmp_path / "completed.json"
    replay.write_json(completion, {"manifest_sha256": pair(base)[1], "run_inputs_sha256": pair(parent_path)[1]})
    output = tmp_path / "partial"
    args = Namespace(manifest=None, reuse_manifest=pair(base), replay_selection=pair(selection),
                     inherit_run_inputs=pair(parent_path), inherit_completion=pair(completion),
                     review=[pair(review)], work_evidence=[pair(work)],
                     incident=pair(incident), evidence=[], output=output, limit=0, parse_timeout=45)
    await replay.replay(args)
    materialized = {r["id"]: r for r in [json.loads(line) for line in (output / "manifest.jsonl").read_text().splitlines()]}
    assert calls == ["b"]
    assert materialized["a"]["page_path"] == rows[0]["page_path"]
    assert materialized["a"]["page_sha256"] == rows[0]["page_sha256"]
    assert materialized["a"]["replay_parser_revision_sha256"] == old_revision
    assert materialized["a"]["fulltext_eligible"] is False
    assert materialized["b"]["page_path"] != rows[1]["page_path"]
    assert materialized["b"]["replay_parser_revision_sha256"] != old_revision
    assert materialized["failed"]["reparse_status"] == "reused_prior_failure"
    assert all(path.read_bytes() == data for path, data in before.items())
    with sqlite3.connect(output / "reviewed-archive.sqlite") as connection:
        assert connection.execute("SELECT url FROM archive_pages").fetchall() == [(rows[1]["original_url"],)]
    assert (output / "provenance" / replay.digest(old_code)).read_bytes() == old_code
    # A formerly reused row selected in the next generation must become fresh;
    # inherited flags must not corrupt extraction counts or provenance.
    second_selection = tmp_path / "second-selection.json"
    replay.write_json(second_selection, {"schema_version": "expansion-partial-replay-selection-1",
        "base_manifest_sha256": pair(output / "manifest.jsonl")[1], "captures": [{
            "capture_id": "a", "raw_sha256": rows[0]["raw_sha256"], "reason": "Second-generation repair"}]})
    second_args = Namespace(**vars(args))
    second_args.output = tmp_path / "second-partial"
    second_args.reuse_manifest = pair(output / "manifest.jsonl")
    second_args.replay_selection = pair(second_selection)
    second_args.inherit_run_inputs = pair(output / "run-inputs.json")
    second_args.inherit_completion = pair(output / "summary.json")
    await replay.replay(second_args)
    second = {r["id"]: r for r in [json.loads(line) for line in (second_args.output / "manifest.jsonl").read_text().splitlines()]}
    assert calls == ["b", "a"]
    assert not second["a"].get("extraction_reused") and not second["a"].get("record_reused")
    assert "reuse_source_manifest_sha256" not in second["a"]
    assert second["a"]["replay_parser_revision_sha256"] != old_revision
    assert json.loads((second_args.output / "summary.json").read_text())["partial_replay"]["unchanged_extractions"] == 1


@pytest.mark.parametrize("empty", [False, True])
def test_partial_plan_rejects_incomplete_parent_code_provenance(tmp_path, empty):
    code = tmp_path / "one-copy"
    code.write_bytes(b"old module bytes")
    code_hash = replay.digest(code.read_bytes())
    inventory = {"one.py": code_hash, "two.py": code_hash}
    parent_path, selection, completion = [tmp_path / name for name in ("run.json", "selection.json", "completed.json")]
    parent = {"code": inventory, "code_revision_sha256": replay.digest(json.dumps(inventory, sort_keys=True).encode()),
              "preserved_provenance": [] if empty else [{"source": "one.py", "sha256": code_hash, "preserved_path": str(code)}]}
    replay.write_json(parent_path, parent)
    replay.write_json(selection, {"schema_version": "expansion-partial-replay-selection-1", "base_manifest_sha256": "a" * 64, "captures": []})
    replay.write_json(completion, {})

    def pair(path):
        return [str(path), replay.digest(path.read_bytes())]

    args = Namespace(reuse_manifest=["base", "a" * 64], replay_selection=pair(selection),
                     inherit_run_inputs=pair(parent_path), inherit_completion=pair(completion), limit=0)
    with pytest.raises(ValueError, match="code bytes are not preserved"):
        replay.partial_plan(args, [{"id": "one"}], [{"sha256": "a" * 64}])


def test_prepare_partial_selection_exact_join_excludes_controls_and_rejects_wrong_raw(tmp_path):
    base, targets = tmp_path / "base.jsonl", tmp_path / "targets.json"
    base.write_text(json.dumps({"id": "target", "raw_sha256": "1" * 64}) + "\n")
    replay.write_json(targets, {"scope": "Affected body repair", "replay_targets": [
        {"id": "target", "raw_sha256": "1" * 64}], "controls": [{"id": "do-not-replay"}]})

    def pair(path):
        return [str(path), replay.digest(path.read_bytes())]

    output = tmp_path / "selection.json"
    result = replay.prepare_partial_selection(pair(base), [pair(targets)], output)
    assert result["selected_captures"] == 1
    assert json.loads(output.read_text())["captures"][0]["capture_id"] == "target"
    bad = tmp_path / "bad.json"
    replay.write_json(bad, {"scope": "Bad raw", "rows": [{"capture_id": "target", "raw_sha256": "2" * 64}]})
    with pytest.raises(ValueError, match="does not match base capture"):
        replay.prepare_partial_selection(pair(base), [pair(bad)], tmp_path / "bad-selection.json")


@pytest.fixture
def append_inputs(tmp_path, request):
    def pair(path):
        return [str(path), replay.digest(path.read_bytes())]

    def document(name, value):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        replay.write_json(path, value)
        return pair(path)

    def manifest(name, rows):
        path = tmp_path / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return pair(path)

    metadata_root, snapshots = tmp_path / "runs", tmp_path / "run-code"
    new_run, old_run = "20261130T120000Z", "20261130T110000Z"
    loaded = {"local_crawler.service.CrawlerService._scrape": "c" * 64, replay._GRAPH_FUNCTION: "e" * 64}
    variant = getattr(request, "param", None)
    current_proof = variant in {"current_collector", "current_collector_mime_mismatch"}
    configuration = {"profile": "lite", "max_input_bytes": 10 * 1024 * 1024}
    code_name = "src/local_crawler/service.py"
    code, revisions, run_metadata = {}, {}, {}
    for run_id, service_bytes in ((new_run, b"known parser"), (old_run, b"older parser")):
        snapshot = snapshots / run_id
        source_file, collector = snapshot / code_name, snapshot / "scripts/collect_expansion_corpus.py"
        for path, data in ((source_file, service_bytes), (collector, b"collector")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        code[run_id] = {code_name: pair(source_file)[1]}
        revisions[run_id] = {
            "parser_revision_sha256": replay.digest(json.dumps(code[run_id], sort_keys=True).encode()),
            "configuration_sha256": replay.digest(json.dumps(configuration, sort_keys=True).encode()),
            "collection_revision_sha256": pair(collector)[1],
            "loaded_code_sha256": replay.digest(json.dumps(loaded, sort_keys=True).encode()),
            "eligibility_policy_sha256": "a" * 64,
        }
        run_metadata[run_id] = document(f"runs/{run_id}.json", revisions[run_id] | {
            "source_hashes": code[run_id], "loaded_function_hashes": loaded, "configuration": configuration,
        })
    prior_run = old_run if current_proof else new_run
    prior_code = code[prior_run]
    prior_revision = replay.digest(json.dumps(prior_code, sort_keys=True).encode())

    def success(capture_id, *, run_id=None, doi=None, suffix=""):
        url = f"https://example.org/{capture_id}{suffix}"
        stamp = "2026-11-30T12:00:00Z" if run_id else "2026-11-30T10:00:00Z"
        page = {"url": url, "final_url": url, "title": capture_id, "engine": "trafilatura", "cached": False,
                "fetched_at": "2026-11-30T12:00:01Z" if run_id else stamp,
                "markdown": (f"Independent main text for {capture_id}. " * 100)}
        if doi:
            page["doi"] = doi
        raw = tmp_path / f"{capture_id}.raw"
        body = f"<html><body>original bytes for {capture_id}</body></html>"
        if variant == "current_collector_mime_mismatch" and capture_id == "collection-newer":
            body = '{"structured": "not a captured HTML body"}'
        raw.write_bytes(body.encode())
        text = tmp_path / f"{capture_id}.md"
        text.write_bytes(page["markdown"].encode())
        if run_id is None:
            page.update(raw_sha256=pair(raw)[1], capture_id=capture_id, extraction_revision_sha256=prior_revision)
        page_spec = document(capture_id + ".json", page)
        row = {"id": capture_id, "original_url": url, "final_url": url, "status": "success",
               "raw_path": pair(raw)[0], "raw_sha256": pair(raw)[1], "fetched_at": stamp, "status_code": 200,
               "fetched_bytes": raw.stat().st_size, "page_path": page_spec[0], "page_sha256": page_spec[1],
               "text_path": pair(text)[0], "text_sha256": pair(text)[1], "literal_body_sha256": pair(text)[1],
               "content_type": "text/html", "content_role": "main_text", "fulltext_eligible": True,
               "admission_reason": "substantive_html_main_text", "doi": doi}
        if run_id is None:
            return row | {"replay_parser_revision_sha256": prior_revision, "retained_work_representative": True}
        return row | revisions[run_id] | {"run_id": run_id}

    failure_raw = tmp_path / "prior-failure.raw"
    failure_raw.write_bytes(b"Previously captured body with failed extraction.")
    originals = [success("prior-duplicate", doi="10.1000/shared"), success("prior-retained"),
                 {"id": "prior-failure", "status": "failed", "fulltext_eligible": False, "error": "original failure",
                  "retained_work_representative": False, "raw_path": str(failure_raw), "raw_sha256": pair(failure_raw)[1]}]
    delta = [
        success("collection-newer", run_id=new_run, doi="10.1000/shared"),
        success("raw-reparse", run_id=old_run),
        success("scope-wrapper", run_id=old_run, suffix=".pdf") | {"scope_policy": {"body_url_suffixes": [".pdf"]}},
        {"id": "no-raw-failure", "status": "failed", "run_id": new_run, "original_url": "https://example.org/fail",
         "fulltext_eligible": False, "error": "no captured response"} | revisions[new_run],
    ]
    decisions = []
    prior_action = None if current_proof else variant
    inherited_parent_review = prior_action == "inherited_parent_review"
    if inherited_parent_review:
        prior_action = "hold_extraction"
    if prior_action:
        scope = "source_identity" if prior_action == "exclude_main_text" else "literal_markdown"
        decisions.append(parent_hold_for(originals[1], decision=prior_action, applies_to=scope))
    schema = {"schema_version": "expansion-corpus-review-decisions-1"}
    review_doc = schema | {"decisions": [] if inherited_parent_review else decisions}
    originals, report = replay.apply_review_decisions(originals, review_doc)
    reports = [report]
    if inherited_parent_review:
        ancestor_holds = schema | {"parent_manifest_sha256": "f" * 64,
                                   "decisions": [decisions[0] | {"raw_path": originals[1]["raw_path"]}]}
        originals, report = replay.apply_review_decisions(originals, ancestor_holds)
        reports.append(report)
    families = replay.summarize_work_families(originals, replay_identity=True)
    retained_ids = families["retained_capture_ids"]
    originals = [row | {"retained_work_representative": row["id"] in retained_ids} for row in originals]
    base_spec = manifest("parent.jsonl", originals)
    delta_spec = manifest("delta.jsonl", delta)
    universe_spec = manifest("universe.jsonl", originals + delta)
    review, work = document("review.json", review_doc), document("work.json", {"schema_version": "expansion-work-evidence-1"})
    request_payload = {"review": [review], "work_evidence": [work]}
    review_roots = [review]
    if inherited_parent_review:
        ancestor_root = document("inherited-parent-holds.json", ancestor_holds)
        request_payload["append_parent_review"] = ancestor_root
        review_roots.append(ancestor_root)
    parent_request = document("request.json", request_payload)
    inputs = document("run-inputs.json", {
        "code": prior_code, "code_revision_sha256": prior_revision, "evidence": dict([*review_roots, work]),
        "preserved_provenance": [{"source": code_name, "sha256": prior_code[code_name],
                                  "preserved_path": str(snapshots / prior_run / code_name)}],
    })
    summary = document("summary.json", {"manifest_sha256": base_spec[1], "run_inputs_sha256": inputs[1],
                                        "rows": len(originals), "reviews": reports,
                                        "work_families": families,
                                        "identity_review": {"promotable_work_representative_capture_ids": retained_ids}})
    completion = document("completed.json", {"manifest_sha256": base_spec[1], "run_inputs_sha256": inputs[1],
                                              "code_revision_sha256": prior_revision, "summary_sha256": summary[1]})
    proof_payload = {"schema_version": "expansion-collector-execution-proof-1",
                     "run_id": new_run, "run_metadata_sha256": run_metadata[new_run][1],
                     "reference_manifest_sha256": base_spec[1], "cold_start_no_operative_drift": True,
                     "verified_operative_function_hashes": {k: v for k, v in loaded.items() if k != replay._GRAPH_FUNCTION},
                     "reason": "Test historical parser comparison."}
    if current_proof:
        proof_payload.update(schema_version="expansion-collector-execution-proof-2",
                             replay_package_sha256=revisions[new_run]["parser_revision_sha256"],
                             collector_source_sha256=revisions[new_run]["collection_revision_sha256"],
                             reason="Test current-package comparison with a different parent parser.")
    proof = document("execution-proof.json", proof_payload)
    proposal = document("cohort.json", {"schema_version": "expansion-incremental-cohort-proposal-1",
                        "parent_manifest_path": base_spec[0], "parent_manifest_sha256": base_spec[1],
                        "parent_ids": len(originals), "current_ids": len(originals) + len(delta),
                        "run_metadata_root": str(metadata_root), "immutable_code_root": str(snapshots),
                        "files": {"full_current_universe": dict(zip(("path", "sha256", "rows"), [*universe_spec, 7])),
                                  "all_new_ids_including_failures": dict(zip(("path", "sha256", "rows"), [*delta_spec, 4]))}})
    attestation = document("execution-attestation.json", {
        "schema_version": "expansion-append-execution-attestation-1", "parent_manifest_sha256": base_spec[1],
        "cohort_proposal_sha256": proposal[1],
        "runs": {run_id: {"run_metadata": dict(zip(("path", "sha256"), spec)),
                          **({"reuse_proof": dict(zip(("path", "sha256"), proof))} if run_id == new_run else {})}
                 for run_id, spec in run_metadata.items()},
    })
    args = Namespace(manifest=None, reuse_manifest=base_spec, replay_selection=None, append_cohort=proposal,
                     append_parent_request=parent_request, append_attestation=attestation,
                     inherit_run_inputs=inputs, inherit_completion=completion, review=review_roots, work_evidence=[work],
                     incident=document("incident.json", {}), evidence=[], output=tmp_path / "append", limit=0,
                     parse_timeout=45)
    return args, originals, delta, pair


@pytest.mark.asyncio
@pytest.mark.parametrize(("force_replay", "parent_hold"), [(False, False), (True, False), (False, True)])
async def test_append_reuses_proven_collection_and_parent_recomputes_union(
    append_inputs, monkeypatch, force_replay, parent_hold,
):
    args, originals, delta, pair = append_inputs
    old_raw = {Path(row["raw_path"]) for row in originals}
    old_reads, parsed = [], []
    check = replay.checked_bytes

    def track_checks(path, sha):
        path = Path(path)
        assert path not in old_raw
        if path in {Path(originals[1]["page_path"]), Path(originals[1]["text_path"])}:
            old_reads.append(path.suffix)
        return check(path, sha)

    async def parse(worker, source):
        parsed.append(source["id"])
        check(source["raw_path"], source["raw_sha256"])
        page = json.loads(check(source["page_path"], source["page_sha256"]))
        return page | {"markdown": page["markdown"] + "Fresh verified parser output."}

    monkeypatch.setattr(replay, "checked_bytes", track_checks)
    monkeypatch.setattr(replay.BoundedParserWorker, "scrape", parse)
    if force_replay:
        write_forced_selection(args, pair, [{"capture_id": delta[0]["id"], "raw_sha256": delta[0]["raw_sha256"],
                                             "reason": "Verified source adapter repair"}])
    if parent_hold:
        write_parent_review(args, pair, [parent_hold_for(originals[1])])
    output = await replay.replay(args)
    rows = {r["id"]: r for r in map(json.loads, (output / "manifest.jsonl").read_bytes().splitlines())}
    assert len(rows) == 7
    assert sorted(parsed) == (["collection-newer"] if force_replay else []) + ["raw-reparse", "scope-wrapper"]
    assert ".json" in old_reads and ".md" in old_reads
    assert rows["prior-failure"]["error"] == originals[2]["error"]
    assert rows["no-raw-failure"]["status"] == "failed"
    assert rows["prior-duplicate"]["retained_work_representative"] is False
    assert rows["prior-retained"]["prior_raw_verification"] == "inherited_attestation_not_rechecked_this_run"
    assert rows["prior-retained"]["retained_work_representative"] is (not parent_hold)
    assert rows["scope-wrapper"]["admission_reason"] == "source_expected_pdf_body_not_received"
    reused = rows["collection-newer"]
    page = json.loads(Path(reused["page_path"]).read_bytes())
    assert page["capture_id"] == reused["id"] and page["fetched_at"] == delta[0]["fetched_at"]
    if force_replay:
        assert "collection_extraction_provenance" not in page
        assert reused["forced_delta_replay_reason"] == "Verified source adapter repair"
        assert reused["text_sha256"] != delta[0]["text_sha256"]
    else:
        assert page["extraction_revision_kind"] == "collector_execution_attestation"
        assert page["collection_extraction_provenance"]["original_page_fetched_at"] == "2026-11-30T12:00:01Z"
        assert reused["text_sha256"] == delta[0]["text_sha256"]
    assert Path(reused["page_path"]) != Path(delta[0]["page_path"])
    with sqlite3.connect(output / "reviewed-archive.sqlite") as connection:
        urls = {url for (url,) in connection.execute("SELECT url FROM archive_pages")}
        expected = {"collection-newer", "raw-reparse"}
        if not parent_hold:
            expected.add("prior-retained")
        assert urls == {rows[capture_id]["original_url"] for capture_id in expected}
    summary = json.loads((output / "summary.json").read_bytes())
    assert summary["append_replay"]["parent_graph_verified"] is True
    if parent_hold:
        assert rows["prior-retained"]["full_text_eligibility"] == "needs_review"
        assert summary["append_replay"]["post_baseline_parent_hold_capture_ids"] == ["prior-retained"]
        assert summary["reviews"][-1]["admission_exclusions_applied"] == 1
        inputs = json.loads((output / "run-inputs.json").read_bytes())
        assert inputs["evidence"][args.append_parent_review[0]] == args.append_parent_review[1]
    assert summary["append_replay"]["forced_delta_replay_capture_ids"] == (["collection-newer"] if force_replay else [])
    assert summary["append_replay"]["delta_dispositions"] == ({
        "replay_raw": 3, "preserve_acquisition_outcome": 1} if force_replay else {
        "reuse_attested_collection_output": 1, "replay_raw": 2, "preserve_acquisition_outcome": 1})


def parent_hold_for(row, **overrides):
    return {"capture_id": row["id"], "raw_sha256": row["raw_sha256"], "markdown_sha256": row["literal_body_sha256"],
            "decision": "hold_extraction", "applies_to": "literal_markdown", "reason": "Source comparison found missing text.",
            "evidence": {"source_url": row["original_url"]}} | overrides


def write_parent_review(args, pair, decisions, *, parent_sha=None):
    path = args.output.parent / "extra-parent-hold.json"
    replay.write_json(path, {"schema_version": "expansion-corpus-review-decisions-1",
                             "parent_manifest_sha256": parent_sha or args.reuse_manifest[1],
                             "decisions": decisions})
    args.append_parent_review = pair(path)


@pytest.mark.parametrize("mutation", ["parent", "delta", "raw", "body", "url", "status", "duplicate", "text_bytes"])
def test_append_parent_hold_rejects_bad_capture_or_evidence(append_inputs, mutation):
    args, originals, delta, pair = append_inputs
    row = delta[0] if mutation == "delta" else originals[0]
    changes = {
        "raw": {"raw_sha256": "f" * 64},
        "body": {"markdown_sha256": "f" * 64},
        "url": {"evidence": {"source_url": "https://example.org/other"}},
        "status": {"decision": "topic_mismatch"},
    }
    decision = parent_hold_for(row, **changes.get(mutation, {}))
    write_parent_review(args, pair, [decision, decision] if mutation == "duplicate" else [decision],
                        parent_sha="f" * 64 if mutation == "parent" else None)
    parent = json.loads(Path(args.inherit_run_inputs[0]).read_bytes())
    if mutation == "text_bytes":
        Path(row["text_path"]).write_bytes(b"tampered body bytes")
    with pytest.raises(ValueError, match="Invalid append parent hold|exact approved parent|SHA256 mismatch"):
        replay.prepare_append_parent_review(args.append_parent_review, originals, parent, args.reuse_manifest[1])


@pytest.mark.asyncio
async def test_ordinary_append_review_root_still_cannot_target_parent(append_inputs):
    args, originals, _, pair = append_inputs
    write_parent_review(args, pair, [parent_hold_for(originals[1])])
    args.review.append(args.append_parent_review)
    args.append_parent_review = None
    with pytest.raises(ValueError, match="Append review additions must address delta captures"):
        await replay.replay(args)
    assert not args.output.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("append_inputs", ["hold_extraction", "exclude_main_text"], indirect=True)
async def test_append_parent_cannot_rehold_an_admission_review_exclusion(append_inputs):
    args, originals, _, pair = append_inputs
    already_excluded = originals[1]
    assert already_excluded["fulltext_eligible"] is False
    assert already_excluded["pre_review_fulltext_eligible"] is True
    original_manifest = Path(args.reuse_manifest[0]).read_bytes()
    write_parent_review(args, pair, [parent_hold_for(already_excluded, reason="An additional exact-body finding.")])
    with pytest.raises(ValueError, match="already excluded by an admission review"):
        await replay.replay(args)
    assert not args.output.exists()
    assert Path(args.reuse_manifest[0]).read_bytes() == original_manifest


@pytest.mark.asyncio
@pytest.mark.parametrize("append_inputs", ["inherited_parent_review"], indirect=True)
async def test_successor_append_verifies_inherited_review_root_without_reopening_ancestor_raw(append_inputs, monkeypatch):
    args, originals, _, _ = append_inputs
    held_capture = originals[1]
    forbidden_raw = Path(held_capture["raw_path"])
    inherited_root = Path(args.review[1][0])
    checks = []
    check = replay.checked_bytes

    def check_artifact(path, expected):
        assert Path(path) != forbidden_raw
        if Path(path) == inherited_root:
            checks.append(expected)
        return check(path, expected)

    async def parse(worker, source):
        return json.loads(check(source["page_path"], source["page_sha256"]))

    monkeypatch.setattr(replay, "checked_bytes", check_artifact)
    monkeypatch.setattr(replay.BoundedParserWorker, "scrape", parse)
    output = await replay.replay(args)
    assert checks and set(checks) == {args.review[1][1]}
    rows = {row["id"]: row for row in map(json.loads, (output / "manifest.jsonl").read_bytes().splitlines())}
    held = rows[held_capture["id"]]
    assert held["fulltext_eligible"] is False and held["pre_review_fulltext_eligible"] is True
    assert held["review_decisions"] == held_capture["review_decisions"]
    summary = json.loads((output / "summary.json").read_bytes())
    assert summary["append_replay"]["parent_graph_verified"] is True
    assert summary["append_replay"]["inherited_review_sidecars"] == "inherited_attestation_not_rechecked_this_run"


@pytest.mark.asyncio
async def test_new_delta_review_still_revalidates_raw_sidecars_before_output(append_inputs):
    args, _, delta, pair = append_inputs
    row = delta[1]
    review_file = args.output.parent / "new-delta-review.json"
    replay.write_json(review_file, {"schema_version": "expansion-corpus-review-decisions-1",
                                    "decisions": [parent_hold_for(row, raw_path=row["raw_path"])]})
    args.review.append(pair(review_file))
    Path(row["raw_path"]).write_bytes(b"Changed delta raw after its review.")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        await replay.replay(args)
    assert not args.output.exists()


def write_forced_selection(args, pair, captures):
    path = args.output.parent / "forced-replays.json"
    cohort = json.loads(Path(args.append_cohort[0]).read_bytes())
    replay.write_json(path, {"schema_version": "expansion-append-replay-selection-1",
                             "parent_manifest_sha256": args.reuse_manifest[1],
                             "cohort_proposal_sha256": args.append_cohort[1],
                             "delta_manifest_sha256": cohort["files"]["all_new_ids_including_failures"]["sha256"],
                             "captures": captures})
    args.append_replay_selection = pair(path)


@pytest.mark.asyncio
async def test_targeted_partial_replay_preserves_inherited_append_admission_scope(append_inputs, monkeypatch):
    args, _, _, pair = append_inputs
    calls = []

    async def parse(worker, source):
        calls.append(source["id"])
        return json.loads(replay.checked_bytes(source["page_path"], source["page_sha256"]))

    monkeypatch.setattr(replay.BoundedParserWorker, "scrape", parse)
    first = await replay.replay(args)
    partial_base = pair(first / "manifest.jsonl")
    initial = {r["id"]: r for r in map(json.loads, Path(partial_base[0]).read_bytes().splitlines())}
    excluded = initial["scope-wrapper"]
    assert excluded["fulltext_eligible"] is False
    assert excluded["admission_reason"] == "source_expected_pdf_body_not_received"
    only_target = initial["raw-reparse"]
    selection = first.parent / "partial-selection.json"
    replay.write_json(selection, {"schema_version": "expansion-partial-replay-selection-1",
                                  "base_manifest_sha256": partial_base[1],
                                  "captures": [{"capture_id": only_target["id"], "raw_sha256": only_target["raw_sha256"],
                                                "reason": "Repair one other extraction."}]})
    calls.clear()
    repair = Namespace(manifest=None, reuse_manifest=partial_base, replay_selection=pair(selection),
                       inherit_run_inputs=pair(first / "run-inputs.json"), inherit_completion=pair(first / "summary.json"),
                       review=args.review, work_evidence=args.work_evidence, incident=args.incident,
                       evidence=[], output=first.parent / "repair", limit=0, parse_timeout=45)
    output = await replay.replay(repair)
    revised = {r["id"]: r for r in map(json.loads, (output / "manifest.jsonl").read_bytes().splitlines())}
    assert calls == ["raw-reparse"]
    inherited = revised["scope-wrapper"]
    for key in ("fulltext_eligible", "admission_reason", "full_text_eligibility", "content_role",
                "raw_path", "raw_sha256", "page_path", "page_sha256", "text_path", "text_sha256",
                "fetched_at", "reprocessed_at", "replay_parser_revision_sha256"):
        assert inherited[key] == excluded[key]
    assert inherited["retained_work_representative"] is False


@pytest.mark.parametrize("variant", ["parent", "wrong_raw", "duplicate", "no_raw"])
def test_append_force_replay_rejects_unanchored_capture(append_inputs, variant):
    args, originals, delta, pair = append_inputs
    row = originals[0] if variant == "parent" else delta[-1] if variant == "no_raw" else delta[0]
    entry = {"capture_id": row["id"], "raw_sha256": row.get("raw_sha256", "a" * 64), "reason": "Adapter repair"}
    if variant == "wrong_raw":
        entry["raw_sha256"] = "f" * 64
    write_forced_selection(args, pair, [entry, entry] if variant == "duplicate" else [entry])
    cohort = json.loads(Path(args.append_cohort[0]).read_bytes())
    anchors = [{"sha256": args.reuse_manifest[1]}, cohort["files"]["all_new_ids_including_failures"]]
    with pytest.raises(ValueError, match="Invalid forced delta replay selection"):
        replay.forced_append_replays(args, delta, anchors)


@pytest.mark.parametrize("mutation", ["drop", "collide", "row_change", "old_raw_change"])
def test_append_cohort_requires_full_exact_universe(append_inputs, mutation):
    args, originals, delta, pair = append_inputs
    proposal_path = Path(args.append_cohort[0])
    proposal = json.loads(proposal_path.read_bytes())
    key = "full_current_universe" if mutation == "old_raw_change" else "all_new_ids_including_failures"
    file = proposal["files"][key]
    if mutation == "drop":
        rows = delta[:-1]
    elif mutation == "collide":
        rows = [originals[0], *delta[1:]]
    elif mutation == "row_change":
        rows = [delta[0] | {"original_url": "https://example.org/wrong"}, *delta[1:]]
    else:
        rows = [originals[0] | {"raw_sha256": "f" * 64}, *originals[1:], *delta]
    path = Path(file["path"])
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    file.update(sha256=pair(path)[1], rows=len(rows))
    proposal_path.write_text(json.dumps(proposal), encoding="utf-8")
    args.append_cohort = pair(proposal_path)
    parents, anchors = replay.load_inputs([args.reuse_manifest])
    with pytest.raises(ValueError, match="missing, unexpected or overlapping|frozen universe record|raw identity"):
        replay.append_plan(args, parents, anchors[0], args.work_evidence)


def test_append_rejects_wrong_loaded_runtime_and_tampered_raw(append_inputs):
    args, _, delta, pair = append_inputs
    proposal = json.loads(Path(args.append_cohort[0]).read_bytes())
    attestation_path = Path(args.append_attestation[0])
    attestation = json.loads(attestation_path.read_bytes())
    ref = attestation["runs"][delta[0]["run_id"]]["reuse_proof"]
    proof_path = Path(ref["path"])
    proof = json.loads(proof_path.read_bytes())
    proof["verified_operative_function_hashes"] = {}
    proof_path.write_text(json.dumps(proof), encoding="utf-8")
    ref["sha256"] = pair(proof_path)[1]
    attestation_path.write_text(json.dumps(attestation), encoding="utf-8")
    args.append_attestation = pair(attestation_path)
    parent = json.loads(Path(args.inherit_run_inputs[0]).read_bytes())
    with pytest.raises(ValueError, match="output reuse is not proved"):
        replay.append_execution_runs(args, proposal, delta, parent, {"sha256": args.reuse_manifest[1]})
    raw = Path(delta[0]["raw_path"])
    raw.write_bytes(b"changed bytes")
    with pytest.raises(ValueError, match="SHA256 mismatch"):
        replay.verify_delta_artifacts(delta[0])


def current_collector_inventory(args, source):
    proposal = json.loads(Path(args.append_cohort[0]).read_bytes())
    run_id = source["run_id"]
    metadata = json.loads((Path(proposal["run_metadata_root"]) / f"{run_id}.json").read_bytes())
    inventory = metadata["source_hashes"] | {
        "scripts/collect_expansion_corpus.py": metadata["collection_revision_sha256"],
    }
    return proposal, inventory


@pytest.mark.asyncio
@pytest.mark.parametrize(("append_inputs", "mode"), [
    ("current_collector", "reuse"),
    ("current_collector", "force"),
    ("current_collector", "qa_hold"),
    ("current_collector_mime_mismatch", "mime_mismatch"),
], indirect=["append_inputs"])
async def test_append_current_package_reuse_preserves_parent_and_validation_paths(append_inputs, monkeypatch, mode):
    args, originals, delta, pair = append_inputs
    proposal, inventory = current_collector_inventory(args, delta[0])
    parent = json.loads(Path(args.inherit_run_inputs[0]).read_bytes())
    assert parent["code"]["src/local_crawler/service.py"] != inventory["src/local_crawler/service.py"]
    policy = replay.load_policy()
    monkeypatch.setattr(replay, "load_policy", lambda: policy)
    monkeypatch.setattr(replay, "ROOT", Path(proposal["immutable_code_root"]) / delta[0]["run_id"])
    monkeypatch.setattr(replay, "code_inventory", lambda: inventory)
    if mode == "force":
        write_forced_selection(args, pair, [{"capture_id": delta[0]["id"], "raw_sha256": delta[0]["raw_sha256"],
                                             "reason": "Known independent extraction correction."}])
    if mode == "qa_hold":
        review = args.output.parent / "delta-reviews.json"
        replay.write_json(review, {"schema_version": "expansion-corpus-review-decisions-1",
                                   "decisions": [parent_hold_for(delta[0])]})
        args.review.append(pair(review))
    parsed = []

    async def parse(worker, source):
        parsed.append(source["id"])
        captured = replay.OfflineCapture()
        captured.row = source
        await captured.fetch(source["original_url"])
        return json.loads(Path(source["page_path"]).read_bytes())

    monkeypatch.setattr(replay.BoundedParserWorker, "scrape", parse)
    output = await replay.replay(args)
    report = {row["id"]: row for row in map(json.loads, (output / "manifest.jsonl").read_bytes().splitlines())}
    assert report["prior-retained"]["replay_parser_revision_sha256"] == originals[1]["replay_parser_revision_sha256"]
    assert report["no-raw-failure"]["append_disposition"] == "preserve_acquisition_outcome"
    assert report["scope-wrapper"]["admission_reason"] == "source_expected_pdf_body_not_received"
    assert report["raw-reparse"]["append_disposition"] == "replay_raw"
    row = report[delta[0]["id"]]
    if mode in {"reuse", "qa_hold"}:
        assert parsed == ["raw-reparse", "scope-wrapper"]
        assert row["text_sha256"] == delta[0]["text_sha256"]
        assert row["extraction_revision_kind"] == "collector_execution_attestation"
        assert row["fulltext_eligible"] is (mode == "reuse")
    else:
        assert parsed == ["collection-newer", "raw-reparse", "scope-wrapper"]
        assert row["append_disposition"] == "replay_raw"
        assert "collection_extraction_provenance" not in row
        if mode == "mime_mismatch":
            assert row["status"] == "failed"
            assert "Unknown captured content identity" in row["error"]


@pytest.mark.parametrize("append_inputs", ["current_collector"], indirect=True)
@pytest.mark.parametrize("mutation", ["parser", "registry", "current_collector", "frozen_collector",
                                      "proof_parser", "proof_collector", "loaded", "parent"])
def test_current_reuse_rejects_incompatible_or_unbound_inputs(append_inputs, mutation):
    args, _, delta, pair = append_inputs
    proposal, inventory = current_collector_inventory(args, delta[0])
    parent = json.loads(Path(args.inherit_run_inputs[0]).read_bytes())
    anchor = {"sha256": args.reuse_manifest[1]}
    if mutation == "parser":
        inventory["src/local_crawler/service.py"] = "a" * 64
    elif mutation == "registry":
        inventory["src/local_crawler/reviewed_extractions.json"] = "b" * 64
    elif mutation == "current_collector":
        inventory["scripts/collect_expansion_corpus.py"] = "c" * 64
    elif mutation == "frozen_collector":
        collector = Path(proposal["immutable_code_root"]) / delta[0]["run_id"] / "scripts/collect_expansion_corpus.py"
        collector.write_bytes(b"modified")
    else:
        changed = {
            "proof_parser": {"replay_package_sha256": "d" * 64},
            "proof_collector": {"collector_source_sha256": "e" * 64},
            "loaded": {"verified_operative_function_hashes": {}},
            "parent": {"reference_manifest_sha256": "f" * 64},
        }[mutation]
        attestation_path = Path(args.append_attestation[0])
        attestation = json.loads(attestation_path.read_bytes())
        proof_ref = attestation["runs"][delta[0]["run_id"]]["reuse_proof"]
        proof_path = Path(proof_ref["path"])
        proof = json.loads(proof_path.read_bytes())
        proof_path.write_text(json.dumps(proof | changed), encoding="utf-8")
        proof_ref["sha256"] = pair(proof_path)[1]
        attestation_path.write_text(json.dumps(attestation), encoding="utf-8")
        args.append_attestation = pair(attestation_path)
    with pytest.raises(ValueError, match="output reuse is not proved|SHA256 mismatch"):
        replay.append_execution_runs(args, proposal, delta, parent, anchor, replay_code=inventory)


@pytest.mark.parametrize("append_inputs", ["current_collector"], indirect=True)
@pytest.mark.parametrize("artifact", ["raw", "page", "text", "capture_id"])
def test_current_reuse_still_rejects_tampered_artifact_or_capture_join(append_inputs, artifact):
    _, _, delta, pair = append_inputs
    row = delta[0]
    if artifact == "capture_id":
        path = Path(row["page_path"])
        page = json.loads(path.read_bytes())
        path.write_text(json.dumps(page | {"capture_id": "foreign"}), encoding="utf-8")
        row["page_sha256"] = pair(path)[1]
        expected = "does not match its capture"
    else:
        Path(row[artifact + "_path"]).write_bytes(b"tampered")
        expected = "SHA256 mismatch"
    with pytest.raises(ValueError, match=expected):
        replay.verify_delta_artifacts(row, check_replay_content=True)
