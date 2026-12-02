"""Reviewer-only frozen source diagnostics; no crawler, network or archive writes."""

import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from lxml import etree, html
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "docs/research/expansion/reviews/incremental/20261130T145717Z"
MANIFEST = ROOT / "docs/research/expansion/cohorts/20261130T145717Z/delta-all-new-ids.jsonl"
ASSIGNMENT = DIR / "source-only-assignment-v1.json"
AUDIT = ROOT / "docs/research/expansion/audits/incremental-20261130T145717Z-capture-only-allrows.json"

EXTRA = {
    "exp-670987dd0199f80e909b": "Pressbooks developed chapter and neural diagram/source-asset control",
    "exp-14c0def4a138d018356f": "Pressbooks normal chapter with seven tables",
    "exp-83a137e733844a1a610a": "Pressbooks glossary and image-loss anomaly",
    "exp-9724dfbb437648964652": "Pressbooks book-home boundary negative control",
    "exp-445f90eea4ee62ef68d1": "Pressbooks image attachment is a component, not another lesson",
    "exp-8da3916d059b562cfc4e": "Nature publisher HTML article, separate from metadata landing",
    "exp-545ae29463f9d9aa2667": "Frontiers source contains full editorial but captured output is boilerplate",
    "exp-1a75a833fea223cd095b": "JATS appendix local-anchor candidate",
    "exp-1dd15c0b59e75adde679": "JATS bibliography appendix local-anchor candidate",
    "exp-1b13285b6be49da5716c": "JATS structured math-cap versus complete literal body",
    "exp-c4260075370d8e43b7a8": "Second JATS structured math-cap control",
    "exp-116969ca7f332ce524d6": "MathML alternative-image href signal",
    "exp-0f44d9998c3880f78536": "ResearchSquare export alternate of a partially captured preprint",
    "exp-b671ff6fa3f204cb1431": "ResearchSquare whole-section loss despite long output",
}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def norm(t):
    return "".join(c for c in unicodedata.normalize("NFKC", t).casefold() if c.isalnum())


def txt(e):
    return " ".join("".join(e.itertext()).split()) if e is not None else ""


def table_cells(t):
    return [[(etree.QName(c).localname, c.get("rowspan", "1"), c.get("colspan", "1"), txt(c)) for c in row if etree.QName(c).localname in {"td", "th"}] for row in t.xpath(".//tr")]


def primary(raw):
    tree = etree.fromstring(raw)
    if etree.QName(tree).localname == "article":
        return tree
    return tree.find(".//article")


def jats_diagnostic(raw, page):
    a = primary(raw)
    b = a.find("body")
    markdown = page["markdown"]
    out = norm(html.fromstring("<div>" + MarkdownIt().render(markdown) + "</div>").text_content())
    paragraphs = []
    for p in b.xpath(".//p"):
        if p.xpath('.//*[local-name()="math"]|.//table|.//disp-quote|.//fig|.//list'):
            continue
        text = txt(p)
        if len(text) < 45:
            continue
        paragraphs.append({"xpath": a.getroottree().getpath(p), "chars": len(text), "present_normalized": norm(text) in out, "probe": text[:180]})
    source_refs = a.xpath("./back//ref[not(ancestor::sub-article)]")
    saved_refs = page.get("references", [])
    tables = []
    for tw in a.xpath(".//table-wrap[not(ancestor::sub-article)]"):
        source_table = tw.find("table")
        if source_table is None:
            continue
        saved = next((t for t in page.get("tables", []) if t.get("id") == tw.get("id")), None)
        parsed = etree.fromstring(saved["xml"].encode()) if saved and saved.get("xml") else None
        tables.append({"id": tw.get("id"), "source_rows": len(source_table.xpath(".//tr")), "source_cells": len(source_table.xpath(".//td|.//th")), "exact_row_cell_text_and_spans": parsed is not None and table_cells(source_table) == table_cells(parsed)})
    source_math = a.xpath('.//*[local-name()="math" and not(ancestor::sub-article)]')
    appendices = []
    for app in a.xpath("./back//app"):
        probes = [txt(x) for x in app.xpath(".//p|.//td|.//th") if len(txt(x)) > 20]
        appendices.append({"id": app.get("id"), "text_probes": len(probes), "missing_text_probes": sum(norm(x) not in out for x in probes), "target_anchor_present": bool(re.search(r'id=["\x27]' + re.escape(app.get("id", "")) + r'["\x27]', markdown))})
    return {
        "article_type": a.get("article-type"),
        "source_title": txt(a.find("./front/article-meta/title-group/article-title")),
        "title_matches": norm(txt(a.find("./front/article-meta/title-group/article-title"))) == norm(page.get("title", "")),
        "plain_paragraphs_tested": len(paragraphs), "paragraph_candidates": [p for p in paragraphs if not p["present_normalized"]],
        "source_reference_count": len(source_refs), "saved_reference_count": len(saved_refs),
        "source_reference_ids": [r.get("id") for r in source_refs], "saved_reference_ids": [r.get("id") for r in saved_refs],
        "tables": tables, "source_math_count": len(source_math), "saved_math_metadata_count": len(page.get("math", [])),
        "literal_markdown_math_count": len(re.findall(r"<(?:\w+:)?math\b", markdown)),
        "appendices": appendices,
        "source_section_titles": [txt(t) for t in b.xpath(".//sec/title")],
        "source_figure_count": len(a.xpath(".//fig[not(ancestor::sub-article)]")),
        "saved_figure_count": len(page.get("figures", [])),
        "scientific_validity": "not_assessed", "images_visually_reviewed": False,
    }


def main():
    rows = list(map(json.loads, MANIFEST.read_text(encoding="utf-8").splitlines()))
    owned = [r for r in rows if r.get("discipline") == "psychology"]
    assignment = next(a for a in json.loads(ASSIGNMENT.read_text(encoding="utf-8"))["assignments"] if a["discipline"] == "psychology")
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    owned_audit = [a for a in audit["rows"] if a["discipline"] == "psychology"]
    selected = set(assignment["initial_manual_source_sample_ids"]) | set(EXTRA)
    selected_rows = []
    for r in owned:
        if r["id"] not in selected:
            continue
        raw = (ROOT / r["raw_path"]).read_bytes()
        pb = (ROOT / r["page_path"]).read_bytes()
        page = json.loads(pb)
        item = {
            "capture_id": r["id"], "selection": EXTRA.get(r["id"], "frozen initial source sample"),
            "source_url": r["final_url"], "raw_path": r["raw_path"], "raw_sha256": sha(raw),
            "page_path": r["page_path"], "page_sha256": sha(pb), "text_path": r["text_path"],
            "markdown_sha256": sha(page["markdown"].encode()), "document_type": r.get("document_type"),
            "captured_eligibility": r.get("full_text_eligibility"), "captured_admission_reason": r.get("admission_reason"),
            "parser_revision_sha256": r.get("parser_revision_sha256"),
        }
        if r.get("document_type") in {"jats", "jats_xml", "xml"} or r["raw_path"].endswith(".xml"):
            item["jats"] = jats_diagnostic(raw, page)
        selected_rows.append(item)
    signal_counts = Counter(s for r in owned_audit for s in r.get("review_signals", []))
    result = {
        "schema_version": "psychology-incremental-source-diagnostics-1",
        "status": "captured_source_only_canonical_pending", "manifest_path": str(MANIFEST.relative_to(ROOT)).replace("\\", "/"), "manifest_sha256": sha(MANIFEST.read_bytes()),
        "assignment_sha256": sha(ASSIGNMENT.read_bytes()), "all_row_audit_path": str(AUDIT.relative_to(ROOT)).replace("\\", "/"), "all_row_audit_sha256": sha(AUDIT.read_bytes()),
        "counts": {"owned_rows": len(owned), "all_row_diagnostics": len(owned_audit), "raw_artifacts": sum(bool(r.get("raw_path")) for r in owned), "saved_outputs": sum(bool(r.get("page_path")) for r in owned), "initial_manual_ids": len(assignment["initial_manual_source_sample_ids"]), "additional_manual_or_anomaly_ids": len(EXTRA), "bounded_source_ids": len(selected_rows)},
        "signal_counts": dict(signal_counts),
        "all_owned_diagnostic_rows": owned_audit,
        "selected_sources": selected_rows,
        "hash_basis_disposition": "Read separate incremental capture-only-disposition.json: normalized_body_hash_disagrees is an audit hash-basis mismatch; exact artifact/literal identities pass. No source corruption inferred.",
        "no_network_or_archive_access": True, "no_product_or_frozen_artifact_changes": True,
        "limits": ["Structural and text probes do not certify every paper's meaning, scientific validity, statistics, figures or math.", "Canonical append output and DB/FTS delivery are not available or checked in this phase.", "Discovery topic is not a verified primary discipline; no psychology 875 count is certified."],
    }
    output = DIR / "psychology-source-diagnostics.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(output.relative_to(ROOT), sha(output.read_bytes()), result["counts"])
    for r in selected_rows:
        if "jats" in r:
            j = r["jats"]
            print(r["capture_id"], "title", j["title_matches"], "para", j["plain_paragraphs_tested"], "candidates", len(j["paragraph_candidates"]), "refs", j["source_reference_count"], j["saved_reference_count"], "tables", len(j["tables"]), "table_bad", sum(not t["exact_row_cell_text_and_spans"] for t in j["tables"]), "math", j["source_math_count"], j["literal_markdown_math_count"])


if __name__ == "__main__":
    main()
