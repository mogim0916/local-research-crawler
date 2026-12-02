"""Offline supplemental diagnostics for economics/social-science samples.

This imports the shared audit for provenance, links, headings, and pagination,
then checks source table cells, chapter labels, captions, and numeric tokens.
Signals require manual source comparison; no field claims semantic validation.
"""

from __future__ import annotations

import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import json
import re
import sys
from urllib.parse import urlsplit

from lxml import html
from trafilatura.utils import decode_file

from audit_corpus import ROOT, inspect, normalized_text, source_scope


FIELD = re.compile(r"econom|sociolog|social[-_ ]science|political[-_ ]science|/plsc-|/socy-", re.I)
NUMBER = re.compile(r"(?<!\w)(?:[$€£]\s*)?[-−+]?\d[\d,]*(?:\.\d+)?(?:\s*(?:%|percent|million|billion|trillion))?(?!\w)", re.I)


def is_relevant(row: dict) -> bool:
    text = " ".join(str(row.get(key, "")) for key in (
        "id", "original_url", "field", "topic", "review_bucket", "subject", "discipline"
    ))
    return bool(FIELD.search(text))


def source_table_checks(raw: bytes, page: dict, url: str) -> dict:
    tree = html.document_fromstring(decode_file(raw))
    scope, selector, _ = source_scope(tree, url)
    if urlsplit(url).hostname == "oyc.yale.edu" and tree.xpath("//main"):
        # Yale course pages contain empty article shells before the populated
        # course panels. Do not reuse that extraction-selection failure.
        scope, selector = copy.deepcopy(tree.xpath("//main")[0]), "yale:main"
    for node in list(scope.xpath('.//script|.//style|.//nav|.//footer|.//form|.//noscript')):
        if node.getparent() is not None:
            node.drop_tree()
    markdown = page.get("markdown", "")
    output_text = normalized_text(markdown)
    tables = []
    for index, table in enumerate(scope.xpath('.//table'), start=1):
        cells = [" ".join(node.text_content().split()) for node in table.xpath('.//th|.//td')]
        cells = [cell for cell in cells if normalized_text(cell)]
        layout_table = bool(table.xpath('.//*[@id="inline_content"]'))
        # Yale embeds an entire lecture in one media-layout table cell. Whole
        # cell concatenation is not a data-table geometry check; paragraphs and
        # chapters are audited separately below.
        checked_cells = [cell for cell in cells if not layout_table or len(cell) < 1000]
        missing = [cell for cell in checked_cells if normalized_text(cell) not in output_text]
        tables.append({
            "table_number": index,
            "table_kind": "media_transcript_layout" if layout_table else "ordinary_table",
            "source_rows": len(table.xpath('.//tr')),
            "source_cells": len(cells),
            "cells_checked_individually": len(checked_cells),
            "long_layout_cells_checked_as_transcript": len(cells) - len(checked_cells),
            "cell_text_missing_count": len(missing),
            "missing_cell_text": [value[:400] for value in missing[:12]],
            "source_first_row": [" ".join(n.text_content().split())[:400] for n in table.xpath('.//tr[1]/*')][:12],
            "row_column_geometry_verified": False,
        })
    chapters = []
    for node in scope.xpath('.//h1|.//h2|.//h3|.//h4|.//strong|.//b'):
        text = " ".join(node.text_content().split())
        if re.match(r"Chapter\s+\d+\b", text, re.I) and text not in chapters:
            chapters.append(text)
    captions = list(dict.fromkeys(" ".join(node.text_content().split()) for node in
        scope.xpath('.//figcaption|.//*[contains(concat(" ",normalize-space(@class)," ")," caption ")]')
        if node.text_content().strip()))
    caption_output = normalized_text(markdown + " " + " ".join(
        str(image.get("caption", "")) for image in page.get("images", []) if isinstance(image, dict)
    ))
    source_numbers = list(dict.fromkeys(" ".join(match[0].split()) for match in NUMBER.finditer(scope.text_content())))
    comparable_markdown = re.sub(r"\\([%$])", r"\1", markdown)
    # Numeric exact-token comparison is stricter than semantic equality and can
    # flag links, formatting, citations, or navigation; never a fail by itself.
    number_missing = [value for value in source_numbers if value not in comparable_markdown]
    result = {
        "source_scope": selector,
        "tables": tables,
        "source_chapter_labels": chapters,
        "missing_chapter_labels": [v for v in chapters if normalized_text(v) not in output_text],
        "source_captions": captions,
        "missing_caption_text": [v for v in captions if normalized_text(v) not in caption_output],
        "source_numeric_token_count": len(source_numbers),
        "exact_numeric_token_missing_count": len(number_missing),
        "exact_numeric_token_missing": number_missing,
        "numeric_missing_is_semantic_failure": False,
    }
    transcripts = tree.xpath('//*[@id="inline_content"]')
    if transcripts:
        paragraphs = [" ".join(p.text_content().split()) for p in transcripts[0].xpath('.//p')
                      if p.text_content().strip()]
        missing_paragraphs = [value for value in paragraphs if normalized_text(value) not in output_text]
        speakers = Counter(" ".join(node.text_content().split()) for node in transcripts[0].xpath('.//strong|.//b')
                           if node.text_content().strip().endswith(":"))
        result["transcript"] = {
            "source_paragraph_count": len(paragraphs),
            "normalized_full_paragraphs_missing_count": len(missing_paragraphs),
            "missing_paragraph_examples": [value[:350] for value in missing_paragraphs[:6]],
            "source_speaker_marker_counts": dict(speakers),
            "output_speaker_marker_counts": {label: output_text.count(normalized_text(label)) for label in speakers},
            "source_first_paragraph": paragraphs[0][:350] if paragraphs else None,
            "source_last_paragraph": paragraphs[-1][-350:] if paragraphs else None,
            "source_transcript_chars": len(transcripts[0].text_content()),
        }
    return result


def audit(row: dict) -> dict:
    try:
        result = inspect(row)
        if row.get("raw_path"):
            raw_bytes = (ROOT / row["raw_path"]).read_bytes()
            result["raw_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
            result["raw_hash_matches_manifest"] = result["raw_sha256"] == row.get("raw_sha256")
        if result.get("status") != "audited":
            return result
        raw_path = ROOT / row["raw_path"]
        raw = raw_path.read_bytes()
        if raw_path.suffix.lower() in {".html", ".htm"}:
            page = json.loads((ROOT / row["output_path"]).read_text(encoding="utf-8"))
            result["social_sciences_diagnostics"] = source_table_checks(
                raw, page, row.get("final_url") or row["original_url"]
            )
        return result
    except Exception as exc:
        return {"id": row.get("id"), "status": "audit_error", "error": f"{type(exc).__name__}: {exc}"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="docs/research/crawl-samples.json")
    parser.add_argument("--reparsed", default="docs/research/reparsed-samples.json")
    parser.add_argument("--include", help="Optional additional sample-ID regular expression")
    parser.add_argument("--output", default="docs/research/reviews/social_sciences.json")
    args = parser.parse_args()
    manifest_path = ROOT / args.manifest
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    selected = [r for r in manifest["samples"] if is_relevant(r)
                or args.include and re.search(args.include, r.get("id", ""))]
    patched_path = ROOT / args.reparsed
    patched_manifest = json.loads(patched_path.read_text(encoding="utf-8")) if patched_path.exists() else {}
    patched = {r["id"]: r for r in patched_manifest.get("samples", [])}
    rows = []
    for row in selected:
        entry = {"id": row["id"], "baseline": audit(row), "manual_review": None}
        if row["id"] in patched:
            entry["reparsed"] = audit(patched[row["id"]])
        rows.append(entry)
    result = {
        "reviewer": "social_sciences/economics",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "review_status": "diagnostics_only_pending_manual_review",
        "scope_note": "Extended robustness samples; no user interest, enrollment, or source preference inferred.",
        "method": "Shared offline audit plus per-cell table text, chapter, caption and numeric-token comparisons. No network requests.",
        "manifest": args.manifest,
        "reparsed_manifest": args.reparsed if patched_path.exists() else None,
        "reparse_snapshot": {
            "reprocessed_at": patched_manifest.get("reprocessed_at"),
            "extraction_revision_sha256": patched_manifest.get("extraction_revision_sha256"),
            "manifest_sha256": hashlib.sha256(patched_path.read_bytes()).hexdigest() if patched_path.exists() else None,
        },
        "summary": {
            "manifest_rows": len(manifest["samples"]),
            "selected_rows": len(rows),
            "baseline_statuses": dict(Counter(r["baseline"]["status"] for r in rows)),
            "reparsed_rows": sum("reparsed" in row for row in rows),
            "manually_reviewed_rows": 0,
        },
        "limits": [
            "Deterministic text equality does not validate table geometry or economic interpretation.",
            "Numeric tokens can belong to navigation or citations; all anomalies need source comparison.",
            "PDF markers do not validate visible graphs, axis labels, formulas, or table alignment.",
            "This script never marks runtime output source_reviewed or model_reviewed.",
        ],
        "rows": rows,
        "findings": [],
    }
    destination = ROOT / args.output
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
