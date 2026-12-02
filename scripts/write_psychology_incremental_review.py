"""Persist bounded reviewer adjudications without altering captured data."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "docs/research/expansion/reviews/incremental/20261130T145717Z"
MANIFEST = ROOT / "docs/research/expansion/cohorts/20261130T145717Z/delta-all-new-ids.jsonl"

READS = {
    "exp-03f18d7a49eec128bd8e": "Read conceptual social-psychology/health-diplomacy framing, opening/closing argument and source section structure; no empirical trial claimed.",
    "exp-0fd6b97f1b5aa858a214": "Read anti-ableism/disability-identity argument and source quotation context; this is a substantive perspective, not an intervention-effect estimate.",
    "exp-0ff6ae52c6605647d40a": "Read title, abstract, treatment-group methodology/results and discussion boundary. H. pylori eradication drug comparison is not psychology-primary; preserve source type even though it labels a retrospective study case-report.",
    "exp-303166869106dc11447c": "Read phubbing/theory-of-mind letter's argument, proposed measurement and limitations; conceptual contribution, not an executed experiment.",
    "exp-68efc0bdbade2e033da7": "Read Korean/Hanja title, historical cooperation and parasite-control argument, six section headings and conclusion; history/public-health policy rather than psychology-primary.",
    "exp-7a9f3b17071054669316": "Read commentary on redundant social-psychological constructs, taxonomy and methodological implications; nine bibliography records retained.",
    "exp-8002ecca96427725af7c": "Read 30-wave Japan COVID panel data-paper methods and data limitations. OSF dataset link is not acquired dataset bytes or an extra work.",
    "exp-8488eb9f1274d3646cc1": "Read retraction notice and its cited original; notice is correctly ineligible MAIN TEXT and does not become the original article.",
    "exp-94ca841b31c8cce69fef": "Read actual ResearchSquare methods/results/discussion and old Introduction-only output; prototype subsequently compared at all 129 visible paragraph positions. Source ages/mean ages inconsistency is preserved, not endorsed or repaired.",
    "exp-96a2a86fa840584a13cc": "Read nuclear-risk editorial opening, health-sector policy conclusion and sources; standalone policy argument, not psychology-primary or a research trial.",
    "exp-a1c68e2fe5a502a73e4f": "Read emotional-regulation/music meta-analysis abstract, study selection/analysis and limitations; source numbers, cells/spans checked mechanically, scientific pooling validity not assessed. Four paragraph candidates are inserted asset labels rather than lost source words.",
    "exp-b90cc5f38361a78d7b88": "Read social-psychological self-control theory applied to state foreign-policy decisions; primary international-relations argument with psychology secondary, not human experiment.",
    "exp-beb359bc1e2c5ea61fb4": "Read SMANA actor-network/governance methodology, workshop implementation and limitations; agri-food governance/social-science primary.",
    "exp-cda375499aa7c698bbf9": "Read Korean emotional-intelligence/clinical-exam association, limitations of self-report and cross-sectional interpretation; psychology/medical-education overlap retained rather than forced exclusion.",
    "exp-dc40cee02bbbb56f727e": "Read erratum replacing figures in another moral-judgment paper; correctly excluded as a separate original research body, linked source identity retained.",
    "exp-ee62edf1c3c3a197b460": "Read Korean TRIPOD+AI reporting guidance and checklist development; clinical prediction/reporting methods, not psychology-primary. Do not present reporting guidance as a validated prediction model.",
    "exp-f2b4e2eb2ad60b8605bb": "Read caregiver psychological-intervention protocol, planned 216-person sample, outcomes and limitations. Future recruitment language is not completed trial evidence.",
    "exp-670987dd0199f80e909b": "Read Pressbooks developed brain/drug chapter objectives, sections, source figures and final bibliography; chapter is substantive while linked attachment is a component.",
    "exp-14c0def4a138d018356f": "Read three chapter regions, gateway-drug framing, objectives, tables and references; source medical claims/dates are not independently validated.",
    "exp-83a137e733844a1a610a": "Read prevention/treatment chapter and actual glossary template definitions; seven definitions and one prevention-levels image reference missing from old output.",
    "exp-9724dfbb437648964652": "Read book welcome/contents/metadata/licence page; correctly not another developed chapter or entire acquired book.",
    "exp-445f90eea4ee62ef68d1": "Read neuron image-attachment caption and licence, not a standalone developed lesson; correctly noncounted component.",
    "exp-8da3916d059b562cfc4e": "Read Nature abstract, results/discussion/methods boundaries and actual figure-1-description. Developed body exists; the figure's panel interpretation and null-valence finding are missing from captured Markdown and image caption.",
    "exp-545ae29463f9d9aa2667": "Read Frontiers Introduction through Conclusion source headings and opening/closing editorial text; old 87-character output is journal impact-factor boilerplate, not the available body.",
    "exp-1a75a833fea223cd095b": "Narrow appendix check: 30 source text/cell probes remain, but app1-kjme-24-1-39-7 target anchor is absent. This is navigation loss, not disappearance of the appendix table.",
    "exp-1dd15c0b59e75adde679": "Narrow bibliography-appendix check: 11 listed-study probes remain, but app1-jkbns-26-017 target anchor is absent.",
    "exp-1b13285b6be49da5716c": "Narrow math-cap check: all 221 MathML structures remain in literal Markdown; the structured math array contains 200. No whole-formula-loss claim or math-semantic certification.",
    "exp-c4260075370d8e43b7a8": "Narrow math/citation check: all 218 MathML structures remain; 200-record metadata cap. Empty intermediate citation xrefs invent visible r2/r3/r4 identifiers in displayed ranges; paragraph words remain.",
    "exp-116969ca7f332ce524d6": "Narrow alternate-equation-asset check: all ten MathML structures remain; unrepresented image alternatives are separate from math-source loss and image pixels were not read.",
    "exp-0f44d9998c3880f78536": "Read export source section boundaries and representative References entries; all 66 references are absent from old export output despite lengthy body.",
    "exp-b671ff6fa3f204cb1431": "Read direct-version section boundary and old Results-dominated output. Entire Background/Methods/Discussion/Conclusions and 66 References are absent despite over 100k output characters.",
}

TOPIC = {
    "exp-0ff6ae52c6605647d40a": (None, "Retrospective H. pylori antibiotic-eradication treatment comparison; medical/clinical primary, not psychology."),
    "exp-68efc0bdbade2e033da7": ("social_sciences", "Historical Korea/Japan parasite-control cooperation and population policy; historical social-science primary."),
    "exp-96a2a86fa840584a13cc": ("social_sciences", "Nuclear weapons and health-sector international policy editorial; psychology is at most supporting context."),
    "exp-b90cc5f38361a78d7b88": ("social_sciences", "State behavior in international-relations crises is the primary object; social psychology supplies the theoretical analogy."),
    "exp-beb359bc1e2c5ea61fb4": ("social_sciences", "Agri-food governance actor-network methodology; not a psychological participant-outcome study."),
    "exp-ee62edf1c3c3a197b460": (None, "Clinical prediction-model reporting checklist guidance; statistics/medical-methods relation does not establish a psychology-primary assignment."),
}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    rows = {r["id"]: r for r in map(json.loads, MANIFEST.read_text(encoding="utf-8").splitlines())}
    dp = DIR / "psychology-source-diagnostics.json"
    diag = json.loads(dp.read_text(encoding="utf-8"))
    pbpath = DIR / "psychology-pressbooks-source-diagnostics.json"
    pb = json.loads(pbpath.read_text(encoding="utf-8"))
    rspath = DIR / "researchsquare-source-review.json"
    rs = json.loads(rspath.read_text(encoding="utf-8"))
    own_rs = [d for d in rs["new_delta_proposed_decisions"] if rows[d["capture_id"]]["discipline"] == "psychology"]
    decisions = []

    def decision(cid, action, reason, finding, primary=None):
        r = rows[cid]
        p = json.loads((ROOT / r["page_path"]).read_text(encoding="utf-8"))
        item = {
            "decision_id": "psychology-incremental-" + cid,
            "capture_id": cid, "source_url": r["final_url"],
            "decision": action, "applies_to": "source_identity" if action == "topic_mismatch" else "literal_markdown",
            "raw_sha256": r["raw_sha256"], "markdown_sha256": hashlib.sha256(p["markdown"].encode()).hexdigest(),
            "page_sha256": r["page_sha256"], "raw_path": r["raw_path"], "page_path": r["page_path"],
            "reason": reason, "evidence": "psychology-source-review.json#/findings/" + finding,
            "expected_fix": "Preserve global body; correct primary topic without forcing an unreviewed replacement." if action == "topic_mismatch" else "Re-extract from same saved raw; compare changed literal body and required source anchors before canonical release.",
            "canonical_output_reviewed": False,
        }
        if action == "topic_mismatch":
            item["reviewed_primary_discipline"] = primary
            item["global_main_text_count_should_change"] = False
        decisions.append(item)

    for r in pb["rows"]:
        if any(not d["present"] for d in r["definitions"]):
            decision(r["capture_id"], "hold_extraction", "Source glossary template definitions are omitted while links remain; chapter8 additionally loses prevention-levels.png.", "PSY-INC-02")
    decision("exp-8da3916d059b562cfc4e", "hold_extraction", "Source #figure-1-desc panel interpretation, arousal and null-valence finding are absent from entire captured JSON; caption reduced to Fig.1.", "PSY-INC-04")
    decision("exp-545ae29463f9d9aa2667", "hold_extraction", "Available Frontiers editorial body is replaced by 87-character journal impact-factor boilerplate. Already ineligible captured output; preserve source for scoped repair.", "PSY-INC-03")
    for cid, (primary, reason) in TOPIC.items():
        decision(cid, "topic_mismatch", reason, "PSY-INC-07", primary)

    findings = {
        "PSY-INC-01": {"severity": "high", "status": "confirmed_capture_loss_prototype_primary_pass_canonical_pending", "summary": "ResearchSquare whole-section and entire bibliography loss; three psychology-owned output scopes overlap the separate cross-discipline seven-hold sidecar.", "evidence_path": str(rspath.relative_to(ROOT)).replace("\\", "/"), "evidence_sha256": sha(rspath), "owned_capture_ids": [d["capture_id"] for d in own_rs], "prototype_report": "researchsquare-prototype-independent-review.json", "no_double_application": "The same three own RS events are linked, not recopied in proposed_decisions."},
        "PSY-INC-02": {"severity": "high", "status": "confirmed_capture_loss_fix_pending", "summary": "Five Pressbooks chapters contain 29 source glossary definitions; 27 full definition texts are absent, and repeated two definitions lack their specific target anchors. Chapter8 loses one instructional image reference.", "evidence_path": str(pbpath.relative_to(ROOT)).replace("\\", "/"), "evidence_sha256": sha(pbpath), "image_pixels_reviewed": False},
        "PSY-INC-03": {"severity": "high", "status": "false_unavailable_body_captured_ineligible", "capture_id": "exp-545ae29463f9d9aa2667", "source_locator": "ArticleContent headings Introduction, Sensory processing and multisensory integration, Cognitive-affective regulation and large-scale networks, Clinical perspectives and methodological advances, Conclusion", "captured_chars": 87, "summary": "Server-rendered editorial exists; old generic scope selected journal metrics. No target overcount because current capture is ineligible."},
        "PSY-INC-04": {"severity": "high", "status": "confirmed_figure_description_loss", "capture_id": "exp-8da3916d059b562cfc4e", "source_locator": "//*[@id='figure-1']/figure/div/div[@id='figure-1-desc']/p", "source_text": "Results indicate successful experimentally assessed ER: Participants reported less intense basic emotions (upper left panel) and showed less intense activity of the M. corrugator supercilii in the emotion regulation condition (upper right panel), as well as less arousal (lower right panel) as compared to the passive viewing condition towards both, the threatening, and the sad film clip. However, there were no differences in valence ratings between the passive viewing and the emotion regulation condition.", "image_caption_retained": "Fig. 1", "source_image_pixels_reviewed": False},
        "PSY-INC-05": {"severity": "low", "status": "confirmed_navigation_and_citation_display_loss_not_body_loss", "appendix_cases": {"exp-1a75a833fea223cd095b": "30/30 tested appendix text/cell probes retained, target app1-kjme-24-1-39-7 missing", "exp-1dd15c0b59e75adde679": "11/11 appendix text probes retained, target app1-jkbns-26-017 missing"}, "citation_case": "exp-c4260075370d8e43b7a8", "citation_evidence": "Source (1–7) includes empty xrefs r2..r6; old renderer displays (1r2r3r4r5r6–7).16 empty source xref nodes; do not invent visible identifier text.", "body_hold_recommended": False},
        "PSY-INC-06": {"severity": "informational", "status": "metadata_cap_not_full_body_loss", "cases": {"exp-1b13285b6be49da5716c": "221 raw MathML and221 literal Markdown MathML; structured math metadata200", "exp-c4260075370d8e43b7a8": "218 raw MathML and218 literal Markdown MathML; structured metadata200", "exp-116969ca7f332ce524d6": "10 raw/literal MathML; image alternatives remain separate asset-reference signals"}, "mathematical_meaning_verified": False},
        "PSY-INC-07": {"severity": "medium", "status": "six_bounded_topic_adjudications_not_all_owned_topics", "capture_ids": list(TOPIC), "summary": "Discovery query intent does not establish primary topic. Six manually read cases are not psychology-primary. Four have clear social-science replacement; two remain unassigned. No global body removal."},
        "PSY-INC-08": {"severity": "informational", "status": "source_status_and_upstream_inconsistency_preserved", "summary": "One retraction and one erratum are correctly noncounted notices. Caregiver intervention is a protocol, not completed results. The ResearchSquare source reports ages23–35 but means42.28/67.28; this is upstream, not a repaired statistic or scientific validity assessment."},
    }
    jats = [r["jats"] for r in diag["selected_sources"] if "jats" in r]
    artifacts = [a for r in diag["all_owned_diagnostic_rows"] for a in r.get("artifacts", {}).values() if isinstance(a, dict) and "hash_matches" in a]
    report = {
        "schema_version": "psychology-incremental-source-review-1", "status": "completed_bounded_source_review_canonical_pending",
        "reviewer": {"role": "existing psychology/cognitive-science reviewer and eight-discipline QA lead", "model": "GPT-6 Astra", "reasoning_effort": "max", "runtime_automatic_model_review": False},
        "manifest": {"path": str(MANIFEST.relative_to(ROOT)).replace("\\", "/"), "sha256": sha(MANIFEST), "phase": "new3792_capture_only"},
        "diagnostics": {"path": str(dp.relative_to(ROOT)).replace("\\", "/"), "sha256": sha(dp), "all_owned_rows": 382, "artifact_hash_checks": len(artifacts), "artifact_hash_mismatches": sum(a["hash_matches"] is not True for a in artifacts), "signal_counts": diag["signal_counts"], "hash_basis_disposition": diag["hash_basis_disposition"]},
        "coverage": {**diag["counts"], "original_vs_output_model_review_ids": list(READS), "model_review_count": len(READS), "pdf_visual_documents": 0, "pdf_visual_pages": 0, "image_pixels_reviewed": False, "canonical_outputs_reviewed": 0, "archive_or_fts_checks": 0, "all_document_meanings_reviewed": False, "psychology_target_verified_count": None},
        "manual_reviews": [{"capture_id": r["capture_id"], "read_scope_and_adjudication": READS[r["capture_id"]], "evidence": {k: r[k] for k in ["raw_path", "raw_sha256", "page_path", "page_sha256", "markdown_sha256", "source_url"]}} for r in diag["selected_sources"]],
        "bounded_jats_checks": {"documents": len(jats), "plain_paragraphs_tested": sum(x["plain_paragraphs_tested"] for x in jats), "paragraph_signals": sum(len(x["paragraph_candidates"]) for x in jats), "paragraph_signal_disposition": "Four music-meta-analysis candidates are source image descriptions separated by inserted source-asset labels; three differential-privacy candidates are confirmed extra visible empty-xref identifiers. No missing paragraph words observed in these seven candidates.", "references_source": sum(x["source_reference_count"] for x in jats), "references_saved": sum(x["saved_reference_count"] for x in jats), "tables_with_exact_rows_cell_text_and_spans": sum(len(x["tables"]) for x in jats), "table_mismatches": sum(not t["exact_row_cell_text_and_spans"] for x in jats for t in x["tables"]), "not_verified": ["scientific/statistical validity", "formula layout/meaning", "image pixels", "tables not present in saved raw", "entire reference truth"]},
        "signal_dispositions": {"all_rows": "All382 have deterministic diagnostics; unselected individual semantic/footnote/asset candidates remain review signals, not silently declared passed.", "hashes": "Exact files/literal bodies match; NFKC hash flags are the documented audit-basis issue.", "paragraphs": "Selected source paragraphs and seven candidates adjudicated as above; unselected source paragraph candidates are not blanket defects.", "references_and_footnotes": "Selected JATS bibliography counts pass; two appendix target anchors and one empty-citation display defect remain. Front-matter boilerplate and table-contained callouts require scope-sensitive review.", "assets": "Pressbooks one actual missing image href confirmed. Alternate-equation image hrefs are not equivalent to missing MathML.", "topic_and_family": "Six topic mismatches are exact source decisions; primary publisher families/remaining topics are unvalidated, not inferred from host or collection query.", "truncation": "Two math metadata caps are disclosed; all literal structures retained. Other unselected bounded fields are not certified complete."},
        "findings": findings, "proposed_decisions": decisions,
        "external_same_event_roots": [{"path": str(rspath.relative_to(ROOT)).replace("\\", "/"), "sha256": sha(rspath), "own_decision_capture_ids": [d["capture_id"] for d in own_rs], "instruction": "Use linked RS decisions once; do not duplicate them as additional events."}],
        "postfix_plan": ["Canonical READY: match source/raw/literal provenance, then inspect changed outputs only for confirmed ResearchSquare/Pressbooks/Frontiers/Nature/appendix-citation repairs.", "Recheck actual saved title/version/status/sections/references and study glossary/figure-description anchors; preserve output holds where body unchanged.", "Use actual Archive.get/FTS on repaired retained cases and absence probes for excluded/held cases only after stage READY.", "Keep topic/counting/family/whole-versus-component judgments separate from body preservation and scientific validity."],
        "limits": ["Captured outputs mix parser revisions; none are certified as new canonical append output.", "The model read bounded original/output regions and 31 cases; all382 diagnostic rows are not382 full semantic reviews.", "No source image pixels or PDFs were visually inspected in this psychology cohort.", "No875 psychology or7000 unique eligible MAIN TEXT attainment is claimed.", "No network requests, product changes, archive writes or frozen-source/output mutations occurred."],
    }
    out = DIR / "psychology-source-review.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(out.relative_to(ROOT), sha(out))
    print(report["coverage"])
    print(report["bounded_jats_checks"])
    print("proposals", len(decisions), "linked RS", len(own_rs))


if __name__ == "__main__":
    main()
