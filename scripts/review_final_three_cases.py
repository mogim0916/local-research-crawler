"""Read-only final delivery checks for two annotation resolutions and one hold."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from lxml import etree

from review_psychology_checkpoint import ReadOnlyArchive


ROOT = Path(__file__).resolve().parents[1]
REVIEWS = ROOT / "docs/research/expansion/reviews"
OLD = ROOT / "data/research-expansion/replays/canonical-partial-20261130T134738Z"
RUN = ROOT / "data/research-expansion/replays/canonical-final-metadata-20261130T142344Z"
EXPECTED_MANIFEST = "c7339ea3dd6e869cdb3790b731616dacffb314df37c9c54bdd7403858040b2b2"
EXPECTED_SUMMARY = "7f5cb65240dee87a5dc607ef6d61b5250311b52ff97c775912430fc9e5c02e66"
IDS = ["exp-3c11e4b2ac5b58f067a5", "exp-ff71c7d195d37d79daa6", "exp-06088021b24c9f49d201"]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path: Path) -> dict:
    return {r["id"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}


def ref(path: Path) -> dict:
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": sha(path)}


def canonical_sha(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def main() -> None:
    manifest = RUN / "manifest.jsonl"
    summary = RUN / "summary.json"
    assert sha(manifest) == EXPECTED_MANIFEST and sha(summary) == EXPECTED_SUMMARY
    before = rows(OLD / "manifest.jsonl")
    after = rows(manifest)
    evidence_path = REVIEWS / "psychology-partial-20261130T134738Z-annotation-resolutions.json"
    evidence = {r["capture_id"]: r for r in read(evidence_path)["resolutions"]}
    database = RUN / "reviewed-archive.sqlite"
    db_hash_before = sha(database)
    archive = ReadOnlyArchive(database)
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    stage_count = connection.execute("SELECT count(*) FROM archive_pages").fetchone()[0]
    fts_count = connection.execute("SELECT count(*) FROM archive_fts").fetchone()[0]
    assert stage_count == fts_count == 1846
    checks = []
    for capture_id in IDS:
        row, old_row = after[capture_id], before[capture_id]
        page_path = Path(row["page_path"])
        page, old_page = read(page_path), read(Path(old_row["page_path"]))
        hashes = {
            key: sha(Path(row[f"{key}_path"])) == row[f"{key}_sha256"]
            for key in ("raw", "page", "text")
        }
        assert all(hashes.values())
        body_digest = hashlib.sha256(page["markdown"].encode("utf-8")).hexdigest()
        assert Path(row["text_path"]).read_bytes() == page["markdown"].encode("utf-8")
        assert row["raw_sha256"] == old_row["raw_sha256"]
        assert body_digest == old_row["text_sha256"] == row["text_sha256"]
        url = page["url"]
        got = archive.get(url, ttl_seconds=10**12)
        query = " ".join(re.findall(r"[^\W_]+", page["title"])[:12])
        hits = [hit for hit in archive.search(query, limit=50) if hit["url"] == url]
        sql_row = connection.execute("SELECT * FROM archive_pages WHERE url=?", (url,)).fetchone()
        fts_row = connection.execute("SELECT url,title,markdown FROM archive_fts WHERE url=?", (url,)).fetchone()
        result = {
            "capture_id": capture_id, "raw_sha256": row["raw_sha256"],
            "page_sha256": row["page_sha256"], "literal_markdown_sha256": body_digest,
            "artifact_hash_checks": hashes, "raw_and_literal_markdown_unchanged": True,
            "text_bytes_exact_markdown": True,
            "query": query, "own_url_search_hits": len(hits),
            "runtime_source_reviewed": page["quality"].get("source_reviewed"),
            "runtime_model_reviewed": page["quality"].get("model_reviewed"),
        }
        if capture_id in evidence:
            ev = evidence[capture_id]
            assert row["fulltext_eligible"] and row["retained_work_representative"]
            assert canonical_sha(page["tables"]) == ev["field_sha256"]
            assert page["tables"] == old_page["tables"]
            source = etree.parse(str(ROOT / row["raw_path"]), etree.XMLParser(resolve_entities=False, no_network=True))
            for table_ev in ev["corrected_table_alt_evidence"]:
                nodes = source.xpath("//*[local-name()='table-wrap' and @id=$id]/*[local-name()='alt-text']", id=table_ev["id"])
                assert len(nodes) == 1
                source_alt = " ".join("".join(nodes[0].itertext()).split())
                assert source_alt == table_ev["alt"]
                assert any(t.get("id") == table_ev["id"] and t.get("alt") == source_alt for t in page["tables"])
            old_quality, new_quality = old_page["quality"], page["quality"]
            reason = ev["resolved_annotation_reason"]
            old_annotations = old_quality.get("reviewed_extraction_findings", [])
            resolved = [a for a in old_annotations if a.get("reason") == reason and a.get("capture_id") == capture_id]
            assert len(resolved) == 1
            assert new_quality.get("reviewed_extraction_findings", []) == [a for a in old_annotations if a not in resolved]
            histories = new_quality["resolved_extraction_findings"]
            old_histories = old_quality.get("resolved_extraction_findings", [])
            added_history = [h for h in histories if h not in old_histories]
            assert all(h in histories for h in old_histories) and len(added_history) == 1
            history = added_history[0]
            assert history["annotation"] == resolved[0]
            assert all(history["resolution"].get(k) == v for k, v in ev.items())
            assert page["warnings"] == [w for w in old_page["warnings"] if w != reason]
            q_exempt = {"reviewed_extraction_findings", "resolved_extraction_findings"}
            assert {k: v for k, v in old_quality.items() if k not in q_exempt} == {
                k: v for k, v in new_quality.items() if k not in q_exempt
            }
            changed_keys = sorted(k for k in set(page) | set(old_page) if page.get(k) != old_page.get(k))
            assert set(changed_keys) <= {"reprocessed_at", "extraction_revision_sha256", "warnings", "quality"}
            assert sql_row is not None and json.loads(sql_row["payload"]) == page
            assert fts_row is not None and fts_row["markdown"] == page["markdown"] and fts_row["title"] == page["title"]
            assert got is not None and {k: v for k, v in got.items() if k != "cached"} == {k: v for k, v in page.items() if k != "cached"}
            assert len(hits) == 1 and hits[0]["quality"] == page["quality"] and hits[0]["warnings"] == page["warnings"]
            result.update({
                "status": "resolved_metadata_annotation_delivered",
                "table_field_sha256": ev["field_sha256"],
                "exact_source_alt_and_saved_field_match": True,
                "old_annotation_preserved_in_resolution_history": True,
                "exact_resolution_evidence_preserved": True,
                "only_obsolete_warning_removed": True,
                "all_unrelated_quality_flags_warnings_and_holds_unchanged": True,
                "changed_page_keys": changed_keys,
                "Archive_get_exact_except_cached": True,
                "Archive_search_quality_and_warnings_exact": True,
                "SQL_payload_and_FTS_body_exact": True,
                "resolution_history_sha256": canonical_sha(history),
            })
        else:
            assert not row["fulltext_eligible"] and not row["retained_work_representative"]
            assert row["full_text_eligibility"] == "needs_review" and row["extraction_reused"]
            assert page == old_page
            holds = [d for d in row["review_decisions"] if d.get("decision") == "hold_extraction"]
            assert len(holds) == 1
            hold = holds[0]
            assert hold["applies_to"] == "literal_markdown" and hold["require_page_sha256"] is False
            assert hold["raw_sha256"] == row["raw_sha256"] and hold["markdown_sha256"] == body_digest
            aliases = {row.get(k) for k in ("original_url", "final_url", "canonical_url")}
            aliases.add(url)
            aliases.discard(None)
            for alias in aliases:
                assert archive.get(alias, ttl_seconds=10**12) is None
                assert connection.execute("SELECT 1 FROM archive_pages WHERE url=?", (alias,)).fetchone() is None
                assert connection.execute("SELECT 1 FROM archive_fts WHERE url=?", (alias,)).fetchone() is None
            assert got is None and sql_row is None and fts_row is None and not hits
            result.update({
                "status": "exact_unrepaired_body_held_and_not_retrievable",
                "manifest_literal_output_hold_applied_once": True,
                "saved_raw_and_page_artifacts_preserved": True,
                "all_observed_URL_aliases_absent_from_archive_get_and_SQL_FTS": True,
                "saved_parser_page_is_historical_output_not_rewritten_as_a_repair": True,
                "visual_evidence_reused_from_writing_reviewer": True,
                "new_visual_review_performed": False,
                "hold_reason": hold["reason"],
            })
        checks.append(result)
    connection.close()
    assert sha(database) == db_hash_before
    assert sha(manifest) == EXPECTED_MANIFEST and sha(summary) == EXPECTED_SUMMARY
    aggregate_path = REVIEWS / "checkpoint-partial-20261130T134738Z-postfix-quality-review.json"
    assert sha(aggregate_path) == "e316594b61b2e21ae263664df9cbcec112c02192c0bb80be184f8e5564dd1cc8"
    report = {
        "schema_version": "final-three-case-import-quality-adjudication-1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "PASS_THREE_CASES_NO_REMAINING_CONFIRMED_QUALITY_BLOCKER_FOR_EXACT_STAGE_IMPORT",
        "inputs": {"manifest": ref(manifest), "summary": ref(summary), "run_inputs": ref(RUN / "run-inputs.json"),
                   "prior_eight_review_index": ref(aggregate_path), "annotation_resolution_evidence": ref(evidence_path)},
        "scope": {"actual_rows_checked": 3, "fresh_JATS_rows": 2, "reused_held_PDF_rows": 1,
                  "new_PDF_visual_pages": 0, "prior_122_review_repeated": False,
                  "stage_count_context_only": stage_count, "all_1846_bodies_semantically_certified": False,
                  "all_rows_integrity_audit_replaced": False, "network_requests": 0,
                  "product_or_main_archive_writes": 0, "stage_database_write_attempts": 0},
        "cases": checks,
        "quality_adjudication": {
            "main_import": "approved_for_this_exact_retained_stage_with_disclosed_limits",
            "exact_manifest_sha256": EXPECTED_MANIFEST,
            "retained_stage_records": 1846,
            "basis": "The sealed eight-reviewer 122-row postfix evaluation plus these three saved/get/search/SQL/FTS checks closes its one new hold and two obsolete-annotation delivery gates.",
            "execution_boundary": "Parent retains ownership of the independent full-row delivery/integrity audit and guarded main-archive import. This reviewer performed neither the full-row audit nor any main import.",
            "scientific_truth_or_complete_visual_fidelity_certified": False,
            "quota_source_family_concentration_or_7000_goal_certified": False,
            "future_captures_included": False,
        },
        "limits": [
            "Exact membership/hash checks prove delivery and preservation, not that every retained PDF equation, table, glyph or page is correct.",
            "The two restored table descriptions are authored source text; their meaning or figure pixels were not independently validated.",
            "Held Chinese-glyph PDF source and parser artifact remain available as evidence; the current unusable body is excluded from this searchable main-text stage.",
            "Runtime model_reviewed/source_reviewed flags are not elevated by these bounded reviews.",
            "Existing metadata, discipline, publisher-family and PDF-fidelity limitations in the eight reports remain in force.",
        ],
        "stage_database_sha256_before_and_after": db_hash_before,
    }
    out = REVIEWS / "checkpoint-final-metadata-20261130T142344Z-quality-adjudication.json"
    md = out.with_suffix(".md")
    assert not out.exists() and not md.exists()
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    md.write_text(
        "마지막 세 건의 확인이 모두 통과했다. 이 검토 범위에서는 manifest `c7339ea3…`의 보존 대상 1,846건을 메인 아카이브에 반영하는 데 남은 확인된 품질 차단 사유가 없다. 전체 전달 무결성 검사와 실제 반영은 상위 작업의 별도 절차다.\n\n"
        "- 표 설명 두 건은 원문·저장 필드가 일치하고, 잘못 남아 있던 경고만 제거됐다. 원래 판정과 해소 근거는 이력에 남았으며 일반 경고와 다른 보류는 유지됐다. 실제 `Archive.get`·검색 응답·FTS에도 같은 상태가 전달된다.\n"
        "- 중국어 글리프가 손상된 PDF 한 건은 같은 원문·본문 해시에 보류가 한 번 적용됐고, 저장소·검색·FTS에서 제외됐다. 원본 증거와 이전 추출 파일은 보존됐다.\n\n"
        "[8분과의 앞선 122건 재검토](checkpoint-partial-20261130T134738Z-postfix-quality-review.md)는 그대로 재사용했다. 이번에는 세 건만 확인했고 새 PDF 시각 검토나 전체 1,846건의 의미 검증을 수행하지 않았다. 7,000건 목표와 분과·출처군 할당 검증은 계속 진행 중이다.\n\n"
        f"[해시와 세부 판정]({out.name}).\n",
        encoding="utf-8", newline="\n",
    )
    print(json.dumps({"report": ref(out), "markdown": ref(md), "cases": len(checks), "stage_records": stage_count}, ensure_ascii=False))


if __name__ == "__main__":
    main()
