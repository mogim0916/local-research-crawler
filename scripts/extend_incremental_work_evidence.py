"""Add explicit education identity evidence without mutating sealed review files."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from local_crawler.work_families import summarize_work_families
from lxml import etree, html

ROOT = Path(__file__).resolve().parents[1]
REL = Path("docs/research/expansion/reviews/incremental/20261130T145717Z")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ref(path):
    return {"path": path.as_posix(), "sha256": sha((ROOT / path).read_bytes())}


def main():
    source_path = REL / "education-source-work-evidence.json"
    source = json.loads((ROOT / source_path).read_text("utf-8"))
    source_ref = ref(source_path)
    assert source_ref["sha256"] == "c01ca967a88eeefd31b89c14782a1eda44d1ccf314a5e874abd16e8d174438d3"
    old_path = REL / "combined-work-evidence-v1.json"
    work = json.loads((ROOT / old_path).read_text("utf-8"))
    rows = [json.loads(x) for x in (ROOT / "docs/research/expansion/cohorts/20261130T145717Z/delta-all-new-ids.jsonl").read_text("utf-8").splitlines()]
    by_id = {r["id"]: r for r in rows}
    for edge in source["reviewed_relationships"]:
        for direction in ["from", "to"]:
            cid = edge[f"{direction}_capture_id"]
            row = by_id[cid]
            raw = (ROOT / row["raw_path"]).read_bytes()
            page = json.loads((ROOT / row["page_path"]).read_text("utf-8"))
            assert sha(raw) == row["raw_sha256"] == edge[f"{direction}_raw_sha256"]
            assert sha(page["markdown"].encode("utf-8")) == row["literal_body_sha256"] == edge[f"{direction}_markdown_sha256"]
    alias, correction = source["reviewed_relationships"]
    assert alias["relationship_type"] == "same_work"
    assert correction["relationship_type"] == "corrects"
    for direction in ["from", "to"]:
        row = by_id[alias[f"{direction}_capture_id"]]
        tree = etree.fromstring((ROOT / row["raw_path"]).read_bytes())
        assert tree.xpath('.//article-meta/article-id[@pub-id-type="doi"]/text()') == ["10.4236/ce.2014.523221"]
        assert tree.xpath('.//article-meta/article-id[@pub-id-type="publisher-id"]/text()') == ["CE-52028"]
    notice_row = by_id[correction["from_capture_id"]]
    tree = html.fromstring((ROOT / notice_row["raw_path"]).read_bytes().decode("utf-8"))
    paragraphs = [" ".join(n.text_content().split()) for n in tree.xpath("//main//p")]
    relevant = [p for p in paragraphs if "Correction to:" in p or "In this article," in p]
    assert len(relevant) == 2
    assert correction["to_doi"] in relevant[0]
    assert "Repeated Studying" in relevant[1] and "Repeated Testing" in relevant[1]
    assert tree.xpath('//meta[@name="citation_doi"]/@content') == [correction["from_doi"]]

    work["previous_version"] = ref(old_path)
    work["created_at"] = datetime.now(timezone.utc).isoformat()
    work["reviewed_relationships"].append({
        "id": "incremental-education-scirp-exact-same-work",
        "relationship": "same_work",
        "left": {"capture_id": alias["from_capture_id"], "raw_sha256": alias["from_raw_sha256"]},
        "right": {"capture_id": alias["to_capture_id"], "raw_sha256": alias["to_raw_sha256"]},
        "evidence": {"source_urls": [alias["from_source_url"], alias["to_source_url"]], "review_report": source_ref, "original_author_proposal": alias, "lead_check": "Both raw byte identities, literal bodies and JATS DOI/publisher-id match."},
    })
    summarize_work_families(rows, work)
    updates = {"schema_version": "reviewed-publication-update-evidence-1", "status": "source_claim_verified_not_target_revision_or_scientific_validation", "source_report": source_ref, "relations": [correction], "direction": "correction_notice_DOI_to_original_article_DOI", "identity_merge_or_work_count_suppression": False, "target_changed_figure_pixels_reviewed": False, "canonical_or_runtime_metadata_applied": False, "separation_reason": "A correction notice and its target retain distinct identities. The work graph only accepts same_work/contains, so corrects is not passed as either relationship."}
    paths = [(REL / "combined-work-evidence-v2.json", work), (REL / "reviewed-publication-update-evidence-v1.json", updates)]
    for path, data in paths:
        assert not (ROOT / path).exists()
        (ROOT / path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(ref(path)))
    scholarly_path = REL / "education-scholarly-html-fix-review.json"
    scholarly_ref = ref(scholarly_path)
    assert scholarly_ref["sha256"] == "0e4b15ac52572a305662e70a027597f7b2c1d692d21bf44201fad704dfdd3b7f"
    addendum = {"schema_version": "incremental-source-review-addendum-1", "previous_summary": ref(REL / "quality-source-review-v1.json"), "decision_root_unchanged": ref(REL / "combined-source-decisions-v1.json"), "current_work_evidence": ref(REL / "combined-work-evidence-v2.json"), "separate_correction_relation": ref(REL / "reviewed-publication-update-evidence-v1.json"), "additional_bounded_prototype_review": scholarly_ref, "source_only_counts_unchanged": {"all_rows": 3792, "bounded_capture_ids": 347, "new_physical_pdf_spots": 210}, "canonical_outputs_reviewed": 0, "db_or_fts_checks": 0, "no_old_frozen_file_modified": True}
    path = REL / "quality-source-review-addendum-v2.json"
    assert not (ROOT / path).exists()
    (ROOT / path).write_text(json.dumps(addendum, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(ref(path)))


if __name__ == "__main__":
    main()
