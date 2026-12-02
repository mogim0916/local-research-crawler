"""Seal the bounded eight-reviewer partial replay index, without archive writes."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REVIEWS = ROOT / "docs/research/expansion/reviews"
OPT = ROOT / "docs/research/expansion/optimization"
RUN = ROOT / "data/research-expansion/replays/canonical-partial-20261130T134738Z"
MANIFEST_SHA = "c2920ed9388e1b81829e91a6ec02998ee22ebed11ce93b2395a8689e287a5e97"
REPORT_SHAS = {
    "mathematics": "82723f19d093274f36f3cb40b55d69e5a96cacf74b15b79dedfe77c302f32a95",
    "computer_science": "5507c64f244d0ba95dd9a8eb371bade7f4504ec3efb5e087a4bec5fcf25f1f29",
    "psychology": "0ceea9e59996ece63e860674c741a812946e19b7474527b768fd8496c474c147",
    "education": "879568907a993b4c133abb8d80d4b71c2e96f84cc2ca312261a73b501e01db6f",
    "philosophy": "b457a09386d5bddbf635f613a1a878479b731457024bbd9f87573bae599f5741",
    "natural_sciences": "6a6a0f014e596b23d75798ddcc6959c6a5474493353a22683fcf7b0e2ad30cf2",
    "social_sciences": "f2fa2af9dffa4fdc973ebd7b2a8af74c9ed322b4410410988b90e811c7d0d9a1",
    "writing_language": "68ec6c0f1e30b1976a68635596a7241f3802a62b473859becd5d67aa1463f5e4",
}


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def ref(path: Path) -> dict:
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": sha(path)}


def selected_ids(discipline: str, report: dict) -> list[str]:
    if discipline == "computer_science":
        return report["selected_capture_ids"]
    if discipline == "psychology":
        return [row["id"] for row in report["selected_checks"]]
    if discipline == "social_sciences":
        return [row["id"] for row in report["records"]]
    if discipline == "writing_language":
        return [row["id"] for row in report["row_checks"]]
    coverage = report["coverage"]
    return coverage.get("selected_capture_ids", coverage.get("selected_ids", []))


def main() -> None:
    manifest_path = RUN / "manifest.jsonl"
    assert sha(manifest_path) == MANIFEST_SHA
    rows = [json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines()]
    by_id = {row["id"]: row for row in rows}
    assert len(by_id) == len(rows) == 3024
    plan_path = REVIEWS / "checkpoint-partial-20261130T134738Z-postfix-plan.json"
    plan = read(plan_path)
    assignments = {row["discipline"]: row for row in plan["assignments"]}
    index = []
    all_selected: list[str] = []
    outcomes = {
        "mathematics": "25 source exclusions and 5 manual glyph holds remain; 9 selected PDFs stay provisional. Two additional signal-based PDF holds are not new visual diagnoses.",
        "computer_science": "Both cover-only holds remain. Exact MIT component suppression and NASA single-work retention pass. Poster subtype is still coarsely projected.",
        "psychology": "Nested figures and accessibility text restored. Two repaired table-alt fields still carry obsolete omission annotations in this stage.",
        "education": "Changed accessibility fields, figure associations and inherited topic decisions pass. Source placeholders are preserved, not interpreted as image descriptions.",
        "philosophy": "All 242 bibliography entries/prefixes restored across four papers. Landing exclusions and PDF holds remain.",
        "natural_sciences": "Five source long descriptions restored; Tong covering-work graph retains one representative; inherited SiC prose-layout hold remains.",
        "social_sciences": "All 18 eLife figures, 14 child captions/anchors and image ownership restored; six saved outputs and retrieval checks pass.",
        "writing_language": "Korean body/back matter restored. Existing holds remain; a newly rendered Chinese-glyph case requires one additional literal-output hold.",
    }
    for discipline, expected_sha in REPORT_SHAS.items():
        path = REVIEWS / f"{discipline}-partial-20261130T134738Z-postfix-review.json"
        assert sha(path) == expected_sha, (discipline, "report changed")
        report = read(path)
        assert MANIFEST_SHA in json.dumps(report), (discipline, "wrong manifest")
        ids = selected_ids(discipline, report)
        expected_ids = assignments[discipline]["partial_selected_capture_ids"]
        assert len(ids) == len(set(ids)) and set(ids) == set(expected_ids), discipline
        all_selected.extend(ids)
        index.append({
            "discipline": discipline,
            "report": ref(path),
            "status": report["status"],
            "selected_row_count": len(ids),
            "selected_capture_ids": ids,
            "pdf_candidate_count": len(assignments[discipline]["pdf_candidate_ids"]),
            "new_pdf_visual_pages": 2 if discipline == "writing_language" else 0,
            "outcome": outcomes[discipline],
            "review_scope": "Bounded changed regions, hash-bound prior evidence and saved delivery; not a new whole-document semantic review.",
        })
    assert len(all_selected) == len(set(all_selected)) == 122
    actual_fresh = {
        row["id"] for row in rows
        if row.get("reparse_status") == "success" and not row.get("extraction_reused", False)
    }
    assert set(all_selected) == actual_fresh

    old_path = OPT / "checkpoint-20261130T123410Z-v2-review-decisions.json"
    assert sha(old_path) == "98ab093ff4f87f9e0e0c02f2bd9d99d2f01e8c278e58eb6b61997dfa62a1a798"
    old_decisions = read(old_path)["decisions"]
    database = RUN / "reviewed-archive.sqlite"
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    db_urls = {row[0] for row in connection.execute("SELECT url FROM archive_pages")}
    fts_urls = {row[0] for row in connection.execute("SELECT url FROM archive_fts")}
    assert len(db_urls) == len(fts_urls) == 1847 and db_urls == fts_urls
    decision_states = []
    for decision in old_decisions:
        capture_id = decision["capture_id"]
        row = by_id[capture_id]
        assert row["raw_sha256"] == decision["raw_sha256"]
        page_path = Path(row["page_path"])
        assert sha(page_path) == row["page_sha256"]
        page = read(page_path)
        body_sha = hashlib.sha256(page["markdown"].encode("utf-8")).hexdigest()
        body_same = body_sha == decision["markdown_sha256"]
        urls = {row.get(key) for key in ("original_url", "final_url", "canonical_url")}
        urls.add(page.get("url"))
        urls.discard(None)
        state = {
            "capture_id": capture_id,
            "decision": decision["decision"],
            "raw_hash_association_matches": True,
            "new_page_sha256": row["page_sha256"],
            "old_markdown_sha256": decision["markdown_sha256"],
            "new_markdown_sha256": body_sha,
            "literal_markdown_unchanged": body_same,
            "fulltext_eligible": row["fulltext_eligible"],
            "retained": row["retained_work_representative"],
            "observed_url_present_in_stage": bool(urls & db_urls),
            "observed_url_present_in_fts": bool(urls & fts_urls),
        }
        if decision["decision"] == "exclude_main_text" or (
            decision["decision"] == "hold_extraction" and body_same
        ):
            assert not row["fulltext_eligible"] and not row["retained_work_representative"]
            assert not (urls & db_urls) and not (urls & fts_urls), capture_id
        decision_states.append(state)
    connection.close()
    counts = Counter(row["decision"] for row in decision_states)
    assert counts == {"exclude_main_text": 36, "hold_extraction": 28, "topic_mismatch": 5, "annotate_extraction": 3}
    repaired_hold_rows = [
        row for row in decision_states
        if row["decision"] == "hold_extraction" and not row["literal_markdown_unchanged"]
    ]
    assert len(repaired_hold_rows) == 7
    assert all(row["retained"] and row["observed_url_present_in_stage"] for row in repaired_hold_rows)
    metadata_pending = [
        row["capture_id"] for row in decision_states
        if row["decision"] == "annotate_extraction" and row["literal_markdown_unchanged"]
    ]
    assert set(metadata_pending) == {"exp-3c11e4b2ac5b58f067a5", "exp-ff71c7d195d37d79daa6"}

    hold_path = OPT / "writing-language-postfix-authoritative-review.json"
    assert sha(hold_path) == "7fefb0d1bc32795c43ae999b320b0391c36d42ee22cee004837dce36e8336c10"
    new_hold = read(hold_path)["decisions"]
    assert len(new_hold) == 1 and new_hold[0]["capture_id"] == "exp-06088021b24c9f49d201"
    assert by_id[new_hold[0]["capture_id"]]["retained_work_representative"]
    report = {
        "schema_version": "eight-reviewer-bounded-postfix-index-1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "eight_actual_reviews_complete_followup_materialization_required",
        "reviewer_model_assignment": "Eight existing GPT-6 Astra Max discipline reviewers requested by user; this index does not establish runtime model orchestration.",
        "inputs": {
            "manifest": ref(manifest_path), "summary": ref(RUN / "summary.json"),
            "owner_post_run_audit": ref(RUN / "post-run-audit.json"),
            "plan": ref(plan_path), "prior72_decisions": ref(old_path),
        },
        "scope": {
            "input_rows_context": 3024, "parse_successes_context": 2330,
            "fresh_selected_rows_checked": 122, "exact_reused_successes_context": 2208,
            "inherited_failed_rows_context": 694, "stage_rows_before_followup": 1847,
            "reviewer_count": 8, "selected_partition_verified": True,
            "pdf_candidates": 60, "new_visual_pdf_pages": 2,
            "visual_page_reviewer": "writing_language", "all_pdf_pages_visually_reviewed": False,
            "prior_102_deep_samples_repeated": False,
            "all_documents_semantically_verified": False,
            "scientific_claims_verified": False,
            "source_family_caps_or_discipline_quotas_certified": False,
            "main_archive_import_performed": False, "goal_7000_complete": False,
        },
        "reviewers": index,
        "cross_review_delivery_checks": {
            "method": "Lead verified sealed report hashes/manifest linkage/122-ID partition, then inspected exact page Markdown and read-only SQL membership for the prior 72 decisions. Source bytes and Archive.get/search checks are documented in the individual reports.",
            "prior72_states": decision_states,
            "source_exclusions_absent_from_stage_and_fts": 36,
            "unchanged_manual_extraction_holds_absent_from_stage_and_fts": 21,
            "repaired_specific_body_holds_verified_by_owning_reviewers": repaired_hold_rows,
            "repaired_long_description_annotation": "exp-4d2ab18ecacb6ceadbba",
            "metadata_annotation_resolutions_pending_delivery": metadata_pending,
            "inherited_topic_decisions_preserved": 5,
        },
        "remaining_import_gates_for_this_stage": [
            {"kind": "new_confirmed_literal_output_hold", "capture_id": new_hold[0]["capture_id"],
             "authoritative_sidecar": ref(hold_path),
             "reviewer_evidence": ref(REVIEWS / "writing_language-partial-20261130T134738Z-postfix-hold.json"),
             "action": "Materialize this one hold and confirm absence from the next isolated stage/FTS. Do not count the lead validation wrapper as a second event."},
            {"kind": "obsolete_metadata_annotations", "capture_ids": metadata_pending,
             "evidence": ref(REVIEWS / "psychology-partial-20261130T134738Z-annotation-resolutions.json"),
             "action": "Replay only these two JATS records with exact field-scoped annotation resolutions, preserve other warnings/holds, and verify saved retrieval payloads."},
        ],
        "duplicate_sidecar_disposition": {
            "validation_only_not_an_additional_input": ref(OPT / "partial-20261130T134738Z-new-review-decisions.json"),
            "same_event_as": ref(hold_path), "new_hold_event_count": 1,
        },
        "nonblocking_limits": [
            "NASA poster subtype remains coarsely projected; eligibility is one standalone public technical poster, not a peer-review assertion.",
            "One reviewed KoreaScience landing variant lacks automatic scope metadata but remains excluded by its source-identity decision.",
            "Korean author-name order, unresolved primary-discipline assignments and source placeholder alt text remain disclosed.",
            "PDF equations, tables, figures, glyph fidelity and page completeness are not certified by zero replacement counts or hash equality.",
            "A changed Markdown hash is not a repair pass by itself; the seven specific repairs above were rechecked against source evidence and staging delivery.",
            "Future phase13/live captures and Federal Register sidearm checks are outside this checkpoint denominator.",
        ],
        "bounded_next_check": "After the two-row derivative is READY, recheck only the two corrected table fields/resolution histories and new-hold delivery, inherit unchanged reviewed bodies by exact hashes, and use the independent all-row delivery audit for the derived stage.",
    }
    out = REVIEWS / "checkpoint-partial-20261130T134738Z-postfix-quality-review.json"
    md = out.with_suffix(".md")
    assert not out.exists() and not md.exists(), "Keep prior sealed reports; use a new revision path."
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    labels = {"mathematics": "수학·통계", "computer_science": "컴퓨터과학", "psychology": "심리·인지", "education": "교육", "philosophy": "철학", "natural_sciences": "자연과학", "social_sciences": "사회과학", "writing_language": "쓰기·언어"}
    lines = [
        "8개 분과의 부분 재처리 검토가 완료됐다. 새로 처리한 122건과 관련된 보류·작품 경계만 재검토했으며, 기존 102개 심층 표본이나 전체 3,024건의 의미를 다시 검증한 것은 아니다.",
        "",
        "이 기록은 manifest `c2920ed9…`의 임시 저장소 1,847건에 묶인다. 본문 복원 7건은 원문·저장본·검색 전달까지 확인됐다. 원문 역할에 따른 제외 36건과 그대로인 추출 보류 21건은 저장소와 FTS에 없다. 다만 새 PDF 문자 손상 보류 1건 적용과 이미 고친 표 설명의 오래된 주석 2건 해소가 남아 있어, 이 저장소를 최종 반영 승인으로 취급하지 않는다.",
        "",
        "| 분과 | 이번 선택 행 | 결과 |", "|---|---:|---|",
    ]
    short = {
        "mathematics": "출처 제외·글리프 보류 유지, 검색 전달 확인",
        "computer_science": "표지만 추출된 PDF 보류 유지, 강의 구성요소 중복 억제 확인",
        "psychology": "하위 그림·설명 복원 확인, 표 주석 2건 정리 대기",
        "education": "접근성 텍스트·그림 연결과 주제 판정 유지 확인",
        "philosophy": "4편의 참고문헌 242개 복원, PDF 보류 유지",
        "natural_sciences": "설명 5개 복원, 책·장 중복과 논문 배치 보류 유지",
        "social_sciences": "그림 18개와 하위 그림 14개 복원 및 검색 확인",
        "writing_language": "한국어 본문 복원, 중국어 글리프 손상 1건 새 보류",
    }
    for item in index:
        discipline = item["discipline"]
        lines.append(f"| [{labels[discipline]}]({Path(item['report']['path']).name}) | {item['selected_row_count']} | {short[discipline]} |")
    lines += [
        "", "PDF 후보는 60건이었다. 새 시각 검토는 쓰기·언어 분과의 2개 물리 페이지이며, 다른 PDF의 기존 시각 근거는 원문과 본문 해시가 같을 때만 재사용했다. 후보 수나 해시 일치를 수식·표·문자 의미의 전체 통과로 해석하지 않는다.",
        "", "새 보류의 실행 판정은 [authoritative sidecar](../optimization/writing-language-postfix-authoritative-review.json) 한 건이다. 같은 판정을 담은 lead 검증용 래퍼를 중복 적용하지 않는다. 두 표 주석은 [필드별 해시 근거](psychology-partial-20261130T134738Z-annotation-resolutions.json)에 따라 해당 경고만 해소하고 다른 보류·일반 한계는 유지한다.",
        "", "다음 검증은 두 JATS 행의 새 저장본·주석 해소 이력·검색 응답과 새 PDF 보류의 색인 제외에 한정한다. 7,000개 목표, 분과별 875개 또는 출처군 집중도 충족은 아직 인증하지 않았다.",
        "", f"상세 해시·판정 연결: [{out.name}]({out.name}).", "",
    ]
    md.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    assert sha(manifest_path) == MANIFEST_SHA
    assert all(sha(REVIEWS / f"{d}-partial-20261130T134738Z-postfix-review.json") == expected for d, expected in REPORT_SHAS.items())
    print(json.dumps({"report": ref(out), "markdown": ref(md), "selected": len(all_selected), "source_exclusions_absent": 36, "unchanged_holds_absent": 21, "new_hold_events": 1}, ensure_ascii=False))


if __name__ == "__main__":
    main()
