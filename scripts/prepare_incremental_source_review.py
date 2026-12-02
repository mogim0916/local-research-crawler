"""Freeze source-only review ownership/samples before the next canonical replay."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
COHORT = ROOT / "docs/research/expansion/cohorts/20261130T145717Z"
OUTPUT = ROOT / "docs/research/expansion/reviews/incremental/20261130T145717Z"
BASE = ROOT / "data/research-expansion/replays/canonical-final-metadata-20261130T142344Z/manifest.jsonl"
DELTA_SHA = "d06aa6506fd749fcb9fc9bb928bb3ba61087ff615e5ccdcb4826a45a1ba9d003"
BASE_SHA = "c7339ea3dd6e869cdb3790b731616dacffb314df37c9c54bdd7403858040b2b2"
ROSTER = {
    "psychology": "/root/source_quality", "mathematics": "/root/review_math",
    "computer_science": "/root/review_cs", "education": "/root/review_education",
    "philosophy": "/root/review_philosophy", "natural_sciences": "/root/review_natural_sciences",
    "social_sciences": "/root/review_social_sciences", "writing_language": "/root/review_writing_language",
}
SEED = hashlib.sha256(f"incremental-source-only-v1|{BASE_SHA}|{DELTA_SHA}".encode()).hexdigest()


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def read_page(row: dict) -> dict:
    path = row.get("page_path")
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def channel(row: dict) -> str:
    return {"scholarly": "academic", "university": "university_learning", "government": "government_public", "news": "news_media"}.get(row.get("source_channel"), row.get("source_channel") or "unknown")


def template(row: dict, page: dict) -> str:
    url = row.get("final_url") or row.get("original_url") or ""
    parsed = urlsplit(url)
    host = (parsed.hostname or "unknown").removeprefix("www.")
    form = row.get("document_type") or "unparsed"
    genre = str(row.get("primary_source_genre") or "unknown")
    if form == "jats_xml":
        article_type = page.get("source_provenance", {}).get("article_type", "unknown")
        layout = "math" if page.get("math_count", 0) else "table_rich" if page.get("table_count", 0) >= 5 else "prose"
        return f"jats/{article_type}/{layout}"
    if host == "federalregister.gov":
        return f"federal_register/{form}/{genre}"
    if host == "documents1.worldbank.org":
        if "procurement" in genre.lower():
            role = "procurement"
        elif any(word in genre.lower() for word in ("financial", "audit", "loan", "financing")):
            role = "finance_audit"
        elif any(word in genre.lower() for word in ("project", "implementation", "commitment", "restructur")):
            role = "project_operations"
        elif any(word in genre.lower() for word in ("poverty", "development report", "working paper", "publication")):
            role = "research_statistical_report"
        else:
            role = "official_report_other"
        return f"world_bank/{form}/{role}"
    if form == "pdf":
        group = "hal_repository" if host == "hal.science" or host.endswith(".hal.science") else host
        return f"pdf/{group}/{genre}"
    if host == "cs50.harvard.edu":
        route = "notes" if "/notes/" in parsed.path else "week_index" if "/weeks/" in parsed.path else "course_home_or_other"
        return f"cs50/{form}/{route}"
    if host == "ocw.mit.edu":
        route = "resource_wrapper" if "/resources/" in parsed.path else "course_page"
        return f"mit_ocw/{form}/{route}"
    if host == "oyc.yale.edu":
        route = "lecture" if "/lecture-" in parsed.path else "course_home_or_other"
        return f"yale/{form}/{route}"
    if "pressbooks" in parsed.path:
        return f"pressbooks/{host}/{form}/chapter"
    if "/issue/" in parsed.path:
        return f"ojs/{host}/{form}/issue_index"
    if "/article/view/" in parsed.path:
        return f"ojs/{host}/{form}/article_or_download_wrapper"
    adapter = page.get("quality", {}).get("adapter", "unspecified")
    return f"{host}/{form}/{adapter}"


def work_key(row: dict) -> str:
    ids = row.get("source_identifiers") or row.get("identifier_assertions") or {}
    identity = row.get("work_id") or row.get("doi") or ids.get("pmcid") or ids.get("pmid") or ids.get("arxiv")
    return str(identity or row.get("raw_sha256") or row["id"])


def rank(row: dict, group: str) -> str:
    return hashlib.sha256(f"{SEED}|{group}|{work_key(row)}".encode()).hexdigest()


def signals(row: dict, page: dict) -> list[str]:
    if not page:
        return []
    quality = page.get("quality", {})
    result = []
    if row.get("document_type") == "pdf":
        for field in ("control_characters", "replacement_characters"):
            if quality.get(field, 0):
                result.append("pdf_" + field)
        if quality.get("text_metrics", {}).get("glyph_name_characters", 0):
            result.append("pdf_glyph_name_signal")
        count = page.get("page_count") or row.get("page_count") or 0
        markers = len(re.findall(r"(?m)^## Page \d+", page.get("markdown", "")))
        if count > 2 and markers <= 1:
            result.append("pdf_possible_cover_only")
    if row.get("fulltext_eligible") is True and len(page.get("markdown", "")) < 1000:
        result.append("short_provisional_body")
    if page.get("title", "").strip() in {"AGENCY:", "Footnotes", "References", "WALS Online"}:
        result.append("generic_or_fragment_title")
    if any(page.get(k) is True for k in ("sections_truncated", "references_truncated", "tables_truncated", "figures_truncated", "source_links_truncated")):
        result.append("structured_truncation_flag")
    return result


def main() -> None:
    delta_path = COHORT / "delta-all-new-ids.jsonl"
    assert sha(delta_path) == DELTA_SHA and sha(BASE) == BASE_SHA
    rows, prior = load_rows(delta_path), load_rows(BASE)
    assert len(rows) == len({r["id"] for r in rows}) == 3792
    assert not ({r["id"] for r in rows} & {r["id"] for r in prior})
    prior_templates = {template(r, read_page(r)) for r in prior if r.get("page_path")}
    prior_raw = defaultdict(list)
    for row in prior:
        if row.get("raw_sha256"):
            prior_raw[row["raw_sha256"]].append(row)
    details = []
    groups = defaultdict(list)
    pages = {}
    mandatory = defaultdict(list)
    cross_base_aliases = []
    for row in rows:
        page = read_page(row)
        pages[row["id"]] = page
        key = template(row, page)
        row_signals = signals(row, page)
        detail = {
            "capture_id": row["id"], "owner": row["discipline"], "raw_path": row.get("raw_path"),
            "raw_sha256": row.get("raw_sha256"), "capture_page_path": row.get("page_path"),
            "capture_page_sha256": row.get("page_sha256"), "capture_text_sha256": row.get("text_sha256"),
            "title": row.get("title"), "source_url": row.get("final_url") or row.get("original_url"),
            "format": row.get("document_type"), "channel_original": row.get("source_channel"),
            "channel_for_sampling_only": channel(row), "declared_genre": row.get("primary_source_genre"),
            "source_template_stratum": key, "stratum_seen_in_approved_base": key in prior_templates,
            "capture_status": row.get("status"), "capture_provisional_eligible": row.get("fulltext_eligible"),
            "precanonical_signals": row_signals,
            "canonical_output_reviewed": False,
        }
        details.append(detail)
        if page and row.get("raw_path"):
            groups[key].append(row)
        if "kffhealthnews.org" in detail["source_url"]:
            mandatory[row["id"]].append("KFF five-case source comparison; prototype and canonical results remain separately gated")
        if row["id"] == "exp-0ee87e08004811f9aace":
            mandatory[row["id"]].append("Previously confirmed exact CS50 course-home exclusion; reuse source evidence and verify frozen membership")
        aliases = prior_raw.get(row.get("raw_sha256"), [])
        if aliases:
            cross_base_aliases.append({
                "new_capture_id": row["id"], "raw_sha256": row["raw_sha256"],
                "base_capture_ids": [r["id"] for r in aliases],
                "same_recorded_text_hash_base_ids": [r["id"] for r in aliases if r.get("text_sha256") and r.get("text_sha256") == row.get("text_sha256")],
                "status": "exact_raw_alias_candidate_not_automatic_work_merge_or_review_release",
            })
    selected = defaultdict(list)
    strata = []
    for group, members in sorted(groups.items()):
        ordinary = [r for r in members if r.get("fulltext_eligible") is True and not signals(r, pages[r["id"]])]
        distinct = []
        seen = set()
        for row in sorted(ordinary, key=lambda r: rank(r, group)):
            key = work_key(row)
            if key not in seen:
                distinct.append(row)
                seen.add(key)
        normal_count = min(len(distinct), 1 if group in prior_templates else 3)
        for row in distinct[:normal_count]:
            selected[row["id"]].append("seeded normal source-template control")
        normal_ids = [r["id"] for r in distinct[:normal_count]]
        if not normal_ids:
            choice = min(members, key=lambda r: rank(r, group + "|boundary"))
            selected[choice["id"]].append("source/template boundary control; no ordinary eligible candidate")
        anomaly_groups = defaultdict(list)
        for row in members:
            for signal in signals(row, pages[row["id"]]):
                anomaly_groups[signal].append(row)
        for signal, affected in anomaly_groups.items():
            representative = min(affected, key=lambda r: rank(r, group + "|" + signal))
            selected[representative["id"]].append(f"representative signal: {signal}; all affected IDs need mechanical disposition")
        strata.append({
            "stratum": group, "new_vs_base": group not in prior_templates,
            "raw_and_output_members": len(members), "normal_candidate_distinct_keys": len(distinct),
            "normal_sample_ids": normal_ids,
            "signal_groups": {signal: [r["id"] for r in affected] for signal, affected in anomaly_groups.items()},
            "semantic_template_equivalence_certified": False,
            "refinement_rule": "Owner must split materially different source layouts/languages discovered by actual inspection and append explained selections; host/declared genre is only the initial sampling key.",
        })
    for capture_id, reasons in mandatory.items():
        selected[capture_id].extend(reasons)
    # Every discipline gets its own ordinary control in addition to global strata.
    for owner in ROSTER:
        candidates = [r for r in rows if r["discipline"] == owner and r.get("page_path") and r.get("raw_path") and r.get("fulltext_eligible") is True]
        if candidates:
            control = min(candidates, key=lambda r: rank(r, "owner-control|" + owner))
            selected[control["id"]].append("seeded owner control for topic and body-boundary inspection")
    by_id = {r["id"]: r for r in rows}
    assignments = []
    for owner, agent in ROSTER.items():
        own = [r for r in rows if r["discipline"] == owner]
        own_selected = sorted(cid for cid in selected if by_id[cid]["discipline"] == owner)
        assignments.append({
            "discipline": owner, "agent": agent, "owned_capture_ids": [r["id"] for r in own],
            "owned_row_count": len(own), "raw_available_count": sum(bool(r.get("raw_path")) for r in own),
            "captured_output_count": sum(bool(r.get("page_path")) for r in own),
            "initial_manual_source_sample_ids": own_selected,
            "initial_manual_source_sample_count": len(own_selected),
            "selected_reasons": {cid: selected[cid] for cid in own_selected},
            "scope": "Frozen capture-only source/old-output review. Canonical replay and stage delivery are pending; do not certify them.",
        })
    report = {
        "schema_version": "incremental-source-only-assignment-1", "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "selection_frozen_precanonical_parent_denominator_coordination_required",
        "proposal": {"path": (COHORT / "cohort-proposal.json").relative_to(ROOT).as_posix(), "sha256": sha(COHORT / "cohort-proposal.json")},
        "delta": {"path": delta_path.relative_to(ROOT).as_posix(), "sha256": DELTA_SHA, "rows": len(rows)},
        "base": {"path": BASE.relative_to(ROOT).as_posix(), "sha256": BASE_SHA, "rows": len(prior)},
        "canonical_output": None,
        "selection_seed": SEED,
        "seed_phase_addendum": "The prior plan included a future canonical hash. For source-only work explicitly authorized before canonical READY, this new predeclared seed uses the immutable base+capture delta only. Keep these source selections later; canonical changes trigger targeted additions, not post-hoc cherry-picking.",
        "sampling_limits": "Normal samples and signal representatives are bounded source inspections, not 3792 semantic judgments. Declared source types and initial strata are provisional; record refinements and additional anomaly cases explicitly.",
        "counts": {
            "new_rows": len(rows), "raw_available": sum(bool(r.get("raw_path")) for r in rows),
            "no_raw": sum(not r.get("raw_path") for r in rows),
            "captured_output_rows": sum(bool(r.get("page_path")) for r in rows),
            "initial_source_sample_rows": len(selected), "template_strata_with_source_and_output": len(strata),
            "new_canonical_rows_reviewed": 0, "unique_main_text_works_certified": None,
            "new_same_raw_base_alias_candidates": len(cross_base_aliases),
            "owner_rows": dict(Counter(r["discipline"] for r in rows)),
        },
        "assignments": assignments, "strata": strata,
        "cross_base_raw_alias_candidates": cross_base_aliases,
        "all_row_details": details,
        "diagnostic_followup": "Attach the separate capture-only all-row audit when complete; its signals need dispositions and may add explained samples. No canonical DB is queried in this phase.",
        "KFF_limit": "Five old short outputs stay unapproved. Compare saved source to separately hashed prototype only when engineer artifacts are READY; canonical reparse delivery must later be checked independently.",
        "base_mutations": 0, "network_requests": 0, "new_evaluation_agents": 0,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    out = OUTPUT / "source-only-assignment-v1.json"
    assert not out.exists()
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    assert sha(delta_path) == DELTA_SHA and sha(BASE) == BASE_SHA
    print(json.dumps({"path": out.relative_to(ROOT).as_posix(), "sha256": sha(out), "counts": report["counts"], "manual_by_owner": {a["discipline"]: a["initial_manual_source_sample_count"] for a in assignments}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
