"""Normalize reviewer proposals without mutating captures, production or archives."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REL = Path("docs/research/expansion/reviews/incremental/20261130T145717Z")
COHORT = Path("docs/research/expansion/cohorts/20261130T145717Z")
EXPECTED_DELTA_SHA = "d06aa6506fd749fcb9fc9bb928bb3ba61087ff615e5ccdcb4826a45a1ba9d003"
DISCIPLINES = ["mathematics", "computer_science", "psychology", "education", "philosophy", "natural_sciences", "social_sciences", "writing_language"]
EXPECTED_OWNED = dict(zip(DISCIPLINES, [350, 665, 382, 391, 370, 449, 493, 692], strict=True))


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read(path: Path) -> tuple[dict, dict]:
    b = (ROOT / path).read_bytes()
    return json.loads(b), {"path": path.as_posix(), "sha256": sha(b)}


def main() -> None:
    delta_path = COHORT / "delta-all-new-ids.jsonl"
    raw_delta = (ROOT / delta_path).read_bytes()
    assert sha(raw_delta) == EXPECTED_DELTA_SHA
    rows = [json.loads(line) for line in raw_delta.splitlines() if line]
    by_id = {row["id"]: row for row in rows}
    assert len(by_id) == len(rows) == 3792
    reports, refs = {}, {}
    for discipline in DISCIPLINES:
        reports[discipline], refs[discipline] = read(REL / f"{discipline}-source-review.json")
    decisions: dict[tuple, dict] = {}
    advisories = []
    binding_checks = {}
    saved_page_urls = {}
    external = []

    def binding(cid: str) -> dict:
        if cid in binding_checks:
            return binding_checks[cid]
        row = by_id[cid]
        raw = (ROOT / row["raw_path"]).read_bytes()
        page_bytes = (ROOT / row["page_path"]).read_bytes()
        page = json.loads(page_bytes)
        md = page["markdown"]
        saved_page_urls[cid] = page["url"]
        assert page["url"] in {row.get("original_url"), row.get("final_url"), row.get("canonical_url")}, cid
        actual = {"raw_sha256": sha(raw), "page_sha256": sha(page_bytes), "markdown_sha256": sha(md.encode("utf-8"))}
        assert actual["raw_sha256"] == row["raw_sha256"], cid
        assert actual["page_sha256"] == row["page_sha256"], cid
        assert actual["markdown_sha256"] == row["literal_body_sha256"], cid
        assert (ROOT / row["text_path"]).read_bytes() == md.encode("utf-8"), cid
        binding_checks[cid] = actual
        return actual

    def add(proposal: dict, report_ref: dict, locator: str, *, action: str | None = None) -> None:
        cid = proposal.get("capture_id") or proposal.get("id")
        selected_action = action or proposal.get("decision") or proposal.get("action") or proposal.get("proposed_action")
        if selected_action not in {"hold_extraction", "exclude_main_text", "topic_mismatch", "annotate_extraction"}:
            advisories.append({"capture_id": cid, "source": report_ref | {"locator": locator}, "proposal": proposal, "applied": False})
            return
        row = by_id[cid]
        actual = binding(cid)
        nested = proposal.get("evidence") if isinstance(proposal.get("evidence"), dict) else {}
        for field, aliases in {
            "raw_sha256": ["raw_sha256"],
            "page_sha256": ["page_sha256", "page_sha256_provenance_only", "capture_page_sha256"],
            "markdown_sha256": ["markdown_sha256", "literal_markdown_sha256", "literal_body_sha256", "page_markdown_utf8_sha256"],
        }.items():
            for obj in [proposal, nested]:
                for alias in aliases:
                    if obj.get(alias):
                        assert obj[alias] == actual[field], (cid, alias, "reviewed binding mismatch")
        scope = "literal_markdown" if selected_action in {"hold_extraction", "annotate_extraction"} else "source_identity"
        evidence = {
            "source_url": saved_page_urls[cid],
            "source_url_verified_from_saved_page": True,
            "observed_original_url": row.get("original_url"),
            "observed_final_url": row.get("final_url"),
            "reviewer_source_url": proposal.get("source_url") or nested.get("source_url"),
            "raw_path": row["raw_path"], "page_path": row["page_path"], "text_path": row["text_path"],
            "review_report": report_ref["path"], "review_report_sha256": report_ref["sha256"], "review_locator": locator,
            "original_proposal": proposal,
        }
        normalized = {
            "capture_id": cid, "decision": selected_action, "applies_to": scope,
            **actual, "require_page_sha256": False,
            "reason": proposal.get("reason") or proposal.get("recommendation") or proposal.get("basis"),
            "evidence": evidence, "canonical_output_reviewed": False,
            "normalization": "Source identity exclusions preserve raw/metadata. Output holds bind raw plus exact UTF-8 Markdown; page hash is provenance only. No decision is released merely because a future body hash differs.",
            "proposal_not_applied": True,
        }
        assert normalized["reason"], cid
        for key in ["content_role", "reviewed_primary_discipline", "expected_fix", "release_condition"]:
            if key in proposal:
                normalized[key] = proposal[key]
        key = (cid, "admission" if selected_action in {"hold_extraction", "exclude_main_text"} else selected_action)
        if key in decisions:
            old = decisions[key]
            assert (old["decision"], old["raw_sha256"], old["markdown_sha256"]) == (selected_action, actual["raw_sha256"], actual["markdown_sha256"]), (cid, "conflict")
            old.setdefault("corroborating_evidence", []).append(evidence)
        else:
            decisions[key] = normalized

    for n in ["mathematics", "psychology", "natural_sciences", "writing_language"]:
        key = "decisions" if n == "mathematics" else "proposed_decisions"
        for i, p in enumerate(reports[n][key]):
            add(p, refs[n], f"/{key}/{i}")

    cs50_path = Path("docs/research/expansion/optimization/incremental-cs50-home-review-decision.json")
    cs50, cs50_ref = read(cs50_path)
    existing_cs50 = {p["capture_id"] for p in cs50["decisions"]}
    external.append(cs50_ref | {"role": "existing_same_CS50_event_do_not_apply_twice", "capture_ids": sorted(existing_cs50)})
    cs = reports["computer_science"]
    for key in ["proposed_source_identity_exclusions", "proposed_literal_body_holds"]:
        for i, p in enumerate(cs[key]):
            if p["id"] in existing_cs50:
                continue
            add(p, refs["computer_science"], f"/{key}/{i}", action="hold_extraction" if key.endswith("holds") else None)
    for i, p in enumerate(cs["topic_reclassification_recommendations"]):
        add(p, refs["computer_science"], f"/topic_reclassification_recommendations/{i}", action="topic_mismatch")
    advisories.append({"source": refs["computer_science"], "proposal": cs["source_role_correction_candidate"], "applied": False})
    for i, group in enumerate(cs["exact_alias_groups"]):
        if not existing_cs50.intersection(group["ids"]):
            continue
        assert group["all_raw_sha256_equal"] and group["all_canonical_urls_equal"]
        representative = next(cid for cid in group["ids"] if cid in existing_cs50)
        for cid in group["ids"]:
            if cid in existing_cs50:
                continue
            assert binding(cid)["raw_sha256"] == binding(representative)["raw_sha256"]
            assert binding(cid)["markdown_sha256"] == binding(representative)["markdown_sha256"]
            assert by_id[cid]["canonical_url"] == by_id[representative]["canonical_url"]
            add({"id": cid, "action": "exclude_main_text", "reason": "Exact raw/body/canonical-URL alias of the already-reviewed CS50 course welcome/navigation page; not a developed lesson. This binds the alias capture, not a new semantic event.", "same_event_representative": representative}, refs["computer_science"], f"/exact_alias_groups/{i}")

    for i, p in enumerate(reports["philosophy"]["findings"]):
        add(p, refs["philosophy"], f"/findings/{i}", action="hold_extraction" if p["proposed_action"] == "needs_review" else None)
    rs, rs_ref = read(REL / "researchsquare-source-review.json")
    for i, p in enumerate(rs["new_delta_proposed_decisions"]):
        add(p, rs_ref, f"/new_delta_proposed_decisions/{i}")

    # Explicit author sidecars preserve decisions separately from frozen narrative reports.
    edu, edu_ref = read(REL / "education-source-decisions.json")
    for i, p in enumerate(edu["decisions"]):
        add(p, edu_ref, f"/decisions/{i}")
    social_decisions, social_ref = read(REL / "social_sciences-source-proposed-decisions.json")
    for i, p in enumerate(social_decisions["decisions"]):
        add(p, social_ref, f"/decisions/{i}", action="hold_extraction" if p["action"] == "needs_review" else None)
    parent_holds, parent_ref = read(REL / "researchsquare-parent-exact-body-holds-v2.json")
    assert len(parent_holds["decisions"]) == 3
    assert all(p["capture_id"] not in by_id for p in parent_holds["decisions"])
    external.append(parent_ref | {"role": "separate_exact_parent_review_root_not_delta", "capture_ids": [p["capture_id"] for p in parent_holds["decisions"]], "parent_manifest_sha256": parent_holds["parent_manifest_sha256"], "requires_explicit_append_parent_review_option": True})

    def endpoint(cid: str) -> dict:
        return {"capture_id": cid, "raw_sha256": binding(cid)["raw_sha256"]}

    work_edges = []

    def edge(ids: list[str], relation: str, source: dict, locator: str, original: dict) -> None:
        assert len(ids) == 2
        work_edges.append({
            "id": f"incremental-{relation}-{ids[0]}-{ids[1]}", "relationship": relation,
            "left": endpoint(ids[0]), "right": endpoint(ids[1]),
            "evidence": {"source_urls": [by_id[cid].get("final_url") or by_id[cid]["original_url"] for cid in ids], "review_report": source["path"], "review_report_sha256": source["sha256"], "review_locator": locator, "reviewer_evidence": original},
        })

    for i, p in enumerate(cs["proposed_work_evidence"]["reviewed_relationships"]):
        ids = [p["left"]["capture_id"], p["right"]["capture_id"]]
        for side, cid in zip(["left", "right"], ids, strict=True):
            assert p[side]["raw_sha256"] == binding(cid)["raw_sha256"]
        edge(ids, p["relationship"], refs["computer_science"], f"/proposed_work_evidence/reviewed_relationships/{i}", p)
    for i, group in enumerate(cs["exact_alias_groups"]):
        assert group["all_raw_sha256_equal"] and group["all_canonical_urls_equal"]
        assert len({binding(cid)["raw_sha256"] for cid in group["ids"]}) == 1
        for cid in group["ids"][1:]:
            edge([group["ids"][0], cid], "same_work", refs["computer_science"], f"/exact_alias_groups/{i}", group)
    for i, p in enumerate(reports["mathematics"]["identity_and_topic_annotations"]):
        if p["kind"] == "confirmed_exact_raw_alias":
            assert len({binding(cid)["raw_sha256"] for cid in p["ids"]}) == 1
            edge(p["ids"], "same_work", refs["mathematics"], f"/identity_and_topic_annotations/{i}", p)
        else:
            advisories.append({"source": refs["mathematics"] | {"locator": f"/identity_and_topic_annotations/{i}"}, "proposal": p, "applied": False})
    for i, p in enumerate(reports["philosophy"]["identity_and_duplicate_cases"]):
        if p.get("status") in {"confirmed_same_work", "same_article_full_pdf_and_partial_html"}:
            edge(p["ids"], "same_work", refs["philosophy"], f"/identity_and_duplicate_cases/{i}", p)
        else:
            advisories.append({"source": refs["philosophy"] | {"locator": f"/identity_and_duplicate_cases/{i}"}, "proposal": p, "applied": False})

    timestamp = datetime.now(timezone.utc).isoformat()
    sidecar = {
        "schema_version": "expansion-corpus-review-decisions-1", "created_at": timestamp,
        "status": "reviewer_proposals_frozen_capture_scope_not_canonical_approval",
        "frozen_delta": {"path": delta_path.as_posix(), "sha256": EXPECTED_DELTA_SHA},
        "source_reports": list(refs.values()) + [rs_ref, edu_ref, social_ref],
        "decisions": sorted(decisions.values(), key=lambda x: (x["capture_id"], x["decision"])),
        "existing_external_roots_do_not_duplicate": external,
        "non_applying_advisories": advisories,
        "artifact_binding_checks": binding_checks,
        "counts": {"decisions": len(decisions), "by_action": dict(Counter(d["decision"] for d in decisions.values())), "unique_capture_ids": len({d["capture_id"] for d in decisions.values()})},
        "limits": ["Frozen captured outputs only; no append canonical output or DB/FTS reviewed.", "No blanket failure extrapolation from automatic signals. Advisory role corrections are not automatic promotions.", "Changed future Markdown makes an old hold inapplicable, not semantically repaired; require bounded original/output recheck.", "All-row hashes are integrity evidence, not scientific or visual semantic certification."],
    }
    work = {"schema_version": "expansion-work-evidence-1", "created_at": timestamp, "status": "proposed_not_applied", "frozen_delta": sidecar["frozen_delta"], "reviewed_relationships": work_edges, "provider_relationships": [], "limits": ["No fuzzy/title-only merge; unadjudicated work-ID groups remain review signals.", "Contains suppresses component target credit only while an eligible covering work is retained. Preserve every source artifact and quality hold.", "Translations may be one work without verified translation fidelity."]}
    from local_crawler.corpus_review_overlay import apply_review_decisions
    from local_crawler.work_families import summarize_work_families

    _, proposal_validation = apply_review_decisions(rows, sidecar)
    assert not proposal_validation["pending_decisions"]
    summarize_work_families(rows, work)
    sidecar["pure_memory_schema_and_exact_scope_validation"] = {"all_decisions_match_their_frozen_capture": True, "matched_decisions": len(proposal_validation["applied_decisions"]), "no_production_manifest_or_db_modified": True, "not_a_canonical_admission_or_unique_work_count": True}
    coverage_rows, manual_union, physical_union = [], set(), set()
    for name in DISCIPLINES:
        report = reports[name]
        coverage = report["coverage"]
        count = coverage.get("deterministic_row_count", coverage.get("all_row_diagnostics"))
        assert count == EXPECTED_OWNED[name]
        if name == "psychology":
            ids = [r["capture_id"] for r in report["manual_reviews"]]
        else:
            ids = coverage.get("manual_sample_ids", coverage.get("direct_manual_source_sample_ids"))
        assert ids and len(ids) == len(set(ids))
        manual_union.update(ids)
        spots = coverage.get("pdf_visual_spots", [])
        pdf_pages = sum(len(s["physical_pages"]) for s in spots)
        for spot in spots:
            cid = spot.get("id", spot.get("capture_id"))
            for physical_page in spot["physical_pages"]:
                physical_union.add((by_id[cid]["raw_sha256"], physical_page))
        coverage_rows.append({"discipline": name, "report": refs[name], "owned_deterministic_rows": count, "bounded_manual_sample_ids": ids, "bounded_manual_capture_count": len(ids), "pdf_visual_capture_count": len(spots), "new_physical_pdf_page_spots": pdf_pages, "coverage_as_reported": coverage, "canonical_output_review_count": 0, "database_or_fts_check_count": 0, "all_owned_documents_semantically_reviewed": False})
    assert sum(x["owned_deterministic_rows"] for x in coverage_rows) == 3792
    prototypes = []
    for path in sorted((ROOT / REL).glob("*prototype-review.json")):
        obj, ref = read(path.relative_to(ROOT))
        prototypes.append(ref | {"status": obj.get("status"), "not_canonical_approval": True})
    for filename in ["researchsquare-prototype-independent-review.json", "researchsquare-export-independent-review.json", "psychology-jats-draft-independent-review.json", "education-public-text-fix-review.json"]:
        obj, ref = read(REL / filename)
        prototypes.append(ref | {"status": obj.get("status"), "not_canonical_approval": True})
    aggregate = {
        "schema_version": "incremental-eight-reviewer-source-summary-1", "created_at": timestamp,
        "status": "eight_bounded_source_reviews_complete_canonical_append_pending",
        "scope": {"delta": sidecar["frozen_delta"], "all_rows": 3792, "with_raw": 3358, "without_raw": 434, "prior_approved_parent_corpus_broadly_rereviewed": False, "parent_rows_with_separate_explicit_same_body_checks": 3, "explicit_cross_cohort_exception": parent_ref, "new_model_reviewers_spawned": 0},
        "reviewers": coverage_rows,
        "counts": {"shared_all_row_diagnostics": 3792, "summed_manual_capture_scope": sum(x["bounded_manual_capture_count"] for x in coverage_rows), "unique_manually_scoped_capture_ids": len(manual_union), "new_pdf_page_spots_sum": sum(x["new_physical_pdf_page_spots"] for x in coverage_rows), "distinct_raw_pdf_physical_page_pairs": len(physical_union), "new_unique_works_semantically_certified": None, "canonical_rows_reviewed": 0, "archive_get_or_fts_checks": 0},
        "integrity_disposition": {"all_row_audit": "docs/research/expansion/audits/incremental-20261130T145717Z-capture-only-allrows.json", "all_row_audit_sha256": "58a0ba7489abfb1f9d7afc614c7a1f8097f09ba825ff63d76ac9705f2e38a23a", "corrected_hash_basis_disposition": "docs/research/expansion/audits/incremental-20261130T145717Z-capture-only-disposition.json", "disposition_sha256": "2b1ec15638e9fc0814445847fdb5fcf4635101d6b099c4c512b08d747e7d34ec", "artifact_hashes_matching": 9924, "literal_outputs_matching": 3283, "normalized_hash_alerts_adjudicated_auditor_basis_false_alarm": 3274},
        "prototype_rechecks_separate_from_canonical": prototypes,
        "decision_counts": sidecar["counts"],
        "future_canonical_gate": ["Verify frozen append inputs and selected code/overlay/work-ledger hashes.", "Run all-row artifact/identity/admission/DB integrity diagnostics on the new canonical delta, reusing inherited parent evidence.", "Recheck changed source templates, exact defect repairs, unchanged held aliases and work containment. Do not reinterpret changed Markdown hashes as proof of recovery.", "Verify saved canonical pages and actual read-only Archive.get/FTS delivery for the bounded selected cases; preserve generic PDF/figure/math limits.", "Reconcile source-identity exclusions, exact literal holds, separate parent3 holds and non-counted components before any new MAIN TEXT total or import approval."],
        "remaining_limits": ["The 347-or-final-count manually scoped capture IDs are bounded comparisons, not whole-document scientific validation; use calculated counts above.", "No all-PDF-page visual audit, semantic correctness guarantee, publisher-family cap certification or 875-per-discipline verification.", "News/government/learning/research genres remain distinct; source provenance does not imply peer review or factual/legal correctness.", "Source-only report completeness does not mean the 7,000-main-text goal is complete."]
    }
    aggregate["remaining_limits"][0] = f"The {len(manual_union)} manually scoped capture IDs are bounded comparisons, not whole-document scientific validation."
    for name, payload in [("combined-source-decisions-v1.json", sidecar), ("combined-work-evidence-v1.json", work), ("quality-source-review-v1.json", aggregate)]:
        path = ROOT / REL / name
        assert not path.exists(), f"Immutable output already exists: {name}"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"path": path.relative_to(ROOT).as_posix(), "sha256": sha(path.read_bytes())}))
    md_path = ROOT / REL / "quality-source-review-v1.md"
    assert not md_path.exists()
    lines = ["# 신규 코호트 원본 검토", "", f"8분과가 신규 3,792행의 공유 기계 진단과 {len(manual_union)}개 capture의 제한된 원본 대조를 마쳤습니다. 새 canonical 출력과 DB/FTS 검증은 아직 0건입니다. 7,000개 고유 본문 목표의 완료나 전체 의미 정확성을 뜻하지 않습니다.", "", "| 분과 | 진단 행 | 직접 대조 capture | 새 PDF 물리 쪽 spot |", "|---|---:|---:|---:|"]
    for row in coverage_rows:
        lines.append(f"| [{row['discipline']}]({Path(row['report']['path']).name}) | {row['owned_deterministic_rows']} | {row['bounded_manual_capture_count']} | {row['new_physical_pdf_page_spots']} |")
    lines += ["", "초록·목록을 본문으로 세는 문제, 누락된 설명·주석·참고문헌, PDF 문자/수식 손상과 주제 분류를 구분했습니다. 확인된 결정은 [별도 해시 결합 목록](combined-source-decisions-v1.json)에, 작품·부분 관계는 [별도 관계 근거](combined-work-evidence-v1.json)에 보존했습니다. 기존 CS50 판정과 부모 ResearchSquare 3건은 같은 이벤트를 중복 적용하지 않도록 외부 root로 연결했습니다.", "", "9,924개 artifact 해시와 3,283개 literal 본문은 일치했습니다. 정규화 해시 경고 3,274개는 감사기의 비교 기준 차이로 확인된 오경보입니다. 이 무결성 검사는 문장·숫자·그림 의미의 정확성 판정과 다릅니다.", "", "본문 복구 시제품의 원본 대조 PASS는 [JSON 색인](quality-source-review-v1.json)에 별도 기록했습니다. 실제 새 출력과 검색 저장소에서 복구가 전달됐는지 확인하기 전에는 기존 보류를 자동 해제하지 않습니다. 기존 PDF 전체 페이지, 이미지 픽셀, 과학적 주장, 출판사 분산 한도와 분과별 875개 충족은 검증했다고 주장하지 않습니다.", ""]
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"path": md_path.relative_to(ROOT).as_posix(), "sha256": sha(md_path.read_bytes())}))


if __name__ == "__main__":
    main()
