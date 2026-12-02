"""Read-only inventory of frozen Research Square source and captured output."""

import hashlib
import json
import unicodedata
from pathlib import Path

from lxml import html
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
COHORT = ROOT / "docs/research/expansion/cohorts/20261130T145717Z"
OUT = ROOT / "docs/research/expansion/reviews/incremental/20261130T145717Z"


def sha(value):
    return hashlib.sha256(value).hexdigest()


def compact(value):
    return " ".join(value.split())


def words(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def main():
    universe_path = COHORT / "current-universe.jsonl"
    delta_path = COHORT / "delta-all-new-ids.jsonl"
    universe = [json.loads(s) for s in universe_path.read_text(encoding="utf-8").splitlines()]
    delta_ids = {json.loads(s)["id"] for s in delta_path.read_text(encoding="utf-8").splitlines()}
    records = []
    for row in universe:
        if "researchsquare.com" not in row.get("final_url", ""):
            continue
        raw = (ROOT / row["raw_path"]).read_bytes()
        page_bytes = (ROOT / row["page_path"]).read_bytes()
        page = json.loads(page_bytes)
        markdown = page["markdown"]
        tree = html.fromstring(raw)
        rendered = html.fromstring("<div>" + MarkdownIt().render(markdown) + "</div>")
        output_words = words(rendered.text_content())
        modern = bool(tree.xpath('//*[contains(@class,"tw-max-w-reading")]'))
        sections = []
        seen = set()
        for heading in tree.xpath("//h2"):
            ancestors = list(heading.iterancestors())
            if modern:
                if len(ancestors) < 5 or ancestors[2].tag != "button":
                    continue
                scope = ancestors[4]
            else:
                if len(ancestors) < 3 or ancestors[0].tag != "div" or ancestors[2].tag != "body":
                    continue
                scope = ancestors[1]
            path = tree.getroottree().getpath(scope)
            if path in seen:
                continue
            seen.add(path)
            paragraphs = []
            for para in scope.xpath(".//p"):
                text = compact(para.text_content())
                if len(text) < 45:
                    continue
                probe = text[:200]
                paragraphs.append({
                    "xpath": tree.getroottree().getpath(para),
                    "chars": len(text), "source_text_sha256": sha(text.encode()),
                    "probe": probe, "probe_present": words(probe) in output_words,
                })
            label = compact(heading.text_content())
            sections.append({
                "heading": label, "source_xpath": path,
                "source_text_chars": len(compact(scope.text_content())),
                "source_p_count": len(scope.xpath(".//p")),
                "tested_paragraph_probes": len(paragraphs),
                "present_probes": sum(p["probe_present"] for p in paragraphs),
                "paragraph_probes": paragraphs,
            })
        abstract_only = "rs-5132282" in row["final_url"]
        missing = sum(s["tested_paragraph_probes"] - s["present_probes"] for s in sections)
        records.append({
            "capture_id": row["id"], "cohort": "new_delta" if row["id"] in delta_ids else "parent_cross_template_only",
            "source_url": row["final_url"], "doi": row.get("doi"),
            "title": row.get("title"), "discovery_discipline": row.get("discipline"),
            "template": "interactive_section_wrappers" if modern else "standalone_html_export",
            "parser_revision_sha256": row.get("parser_revision_sha256"),
            "raw_path": row["raw_path"], "raw_sha256": sha(raw),
            "page_path": row["page_path"], "page_sha256": sha(page_bytes),
            "text_path": row["text_path"], "markdown_sha256": sha(markdown.encode()),
            "all_capture_hashes_match": sha(raw) == row["raw_sha256"] and sha(page_bytes) == row["page_sha256"] and sha((ROOT / row["text_path"]).read_bytes()) == row["text_sha256"],
            "declared_literal_hash_matches": sha(markdown.encode()) == row["literal_body_sha256"] if row.get("literal_body_sha256") else None,
            "captured_markdown_chars": len(markdown),
            "source_role": "abstract_landing_without_article_body" if abstract_only else "preprint_full_body_source",
            "source_role_basis": "Both rs-5132282 sources have only an Abstract; interactive Full Text wrapper is empty, export has no method/results/reference body." if abstract_only else "Source has substantive multiple article sections beyond abstract (section text/probes below).",
            "source_peer_review_claim": "preprint; no peer-review certification",
            "section_probe_omissions": missing,
            "sections": sections,
            "adjudication": "exclude_main_text/source_identity; preserve metadata and source" if abstract_only else "genuine source body; any confirmed extraction loss requires literal-Markdown output hold, not source exclusion",
            "manual_claim_limit": "Section/genre and representative paragraph comparison; probe counts are diagnostics, not a scientific validity or all-paragraph semantic certificate.",
        })
    result = {
        "schema_version": "researchsquare-source-inventory-1",
        "status": "captured_source_evidence_canonical_pending",
        "frozen_universe": {"path": str(universe_path.relative_to(ROOT)).replace("\\", "/"), "sha256": sha(universe_path.read_bytes())},
        "frozen_delta": {"path": str(delta_path.relative_to(ROOT)).replace("\\", "/"), "sha256": sha(delta_path.read_bytes())},
        "counts": {"captured_sources": len(records), "new_delta": sum(r["cohort"] == "new_delta" for r in records), "full_body_sources": sum(r["source_role"] == "preprint_full_body_source" for r in records), "abstract_only_sources": sum(r["source_role"] != "preprint_full_body_source" for r in records)},
        "method": "Offline lxml DOM scopes and rendered captured Markdown; paragraph prefix presence normalized to NFKC alphanumeric. Source section order/labels and first/last probes inspected independently. Missing-probe signals require local inspection, especially tables/math.",
        "records": records,
        "no_network": True, "no_product_changes": True, "no_canonical_or_archive_checks": True,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "researchsquare-source-inventory.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(path.relative_to(ROOT), sha(path.read_bytes()))
    for r in records:
        print(r["capture_id"], r["cohort"], r["template"], r["source_role"], "chars", r["captured_markdown_chars"], "missing", r["section_probe_omissions"], [(s["heading"], s["present_probes"], s["tested_paragraph_probes"]) for s in r["sections"]])


if __name__ == "__main__":
    main()
