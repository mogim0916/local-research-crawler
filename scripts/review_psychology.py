"""Offline psychology source-coverage checks; manual review is recorded separately."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from lxml import html

from audit_corpus import independent_html_decode, normalized_text, source_scope

ROOT = Path(__file__).resolve().parents[1]


def in_scope(row: dict) -> bool:
    url = row.get("original_url", "")
    return row.get("discipline") == "psychology" or "psyc-110" in url or "9-00sc-introduction-to-psychology" in url


def inspect(row: dict) -> dict:
    record = {key: row.get(key) for key in ("id", "original_url", "status", "content_kind", "raw_path", "output_path")}
    record["model_manually_reviewed_by_script"] = False
    record["diagnostics"] = []
    if not row.get("output_path") or row.get("status") not in {"success", "reprocessed"}:
        record["error"] = row.get("error")
        return record
    page = json.loads((ROOT / row["output_path"]).read_text(encoding="utf-8"))
    raw = (ROOT / row["raw_path"]).read_bytes()
    record.update(content_chars=len(page["markdown"]), engine=page["engine"], title=page.get("title"), published_at=page.get("published_at"))
    if raw.startswith(b"%PDF-"):
        record["pdf_math_figure_verification"] = "not_performed_by_script"
        return record
    decoded, basis = independent_html_decode(raw)
    tree = html.document_fromstring(decoded, parser=html.HTMLParser(no_network=True, recover=True, remove_comments=True))
    scope, selector, _ = source_scope(tree, row.get("final_url") or row["original_url"])
    output = normalized_text(page["markdown"])
    record.update(source_scope=selector, independent_source_decoding=basis)
    inline = tree.xpath('//*[@id="inline_content"]')
    if inline:
        transcript = inline[0]
        paragraphs = [normalized_text(html.tostring(node, encoding="unicode", with_tail=False)) for node in transcript.xpath('.//p')]
        paragraphs = [value for value in paragraphs if len(value.split()) >= 3]
        source_counts = Counter(paragraphs)
        missing = {}
        boundary_changes = []
        compact_output = output.replace(" ", "")
        for value, needed in source_counts.items():
            found = output.count(value)
            if found < needed:
                compact_found = compact_output.count(value.replace(" ", ""))
                if compact_found >= needed:
                    boundary_changes.append(value[:120])
                else:
                    missing[value] = needed - found
        chapters = [" ".join(node.text_content().split()) for node in transcript.xpath('.//h3')]
        chapter_missing = [value for value in chapters if normalized_text(value) not in output]
        record["transcript"] = {
            "source_paragraph_count": len(paragraphs),
            "paragraph_occurrences_missing": sum(missing.values()),
            "missing_paragraph_examples": [value[:120] for value in list(missing)[:3]],
            "paragraphs_with_word_boundary_changes": len(boundary_changes),
            "word_boundary_examples": boundary_changes[:3],
            "source_chapter_count": len(chapters),
            "chapter_headings_missing": chapter_missing,
            "all_text_semantics_verified": False,
        }
        if missing:
            record["diagnostics"].append("transcript_paragraph_occurrences_missing")
        if chapter_missing:
            record["diagnostics"].append("transcript_chapters_missing")
    assignments = []
    for block in tree.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," field--name-field-session-assignment ")]'):
        entries = block.xpath('.//p|.//li') or [block]
        assignments.extend(normalized_text(" ".join(entry.itertext())) for entry in entries)
    assignments = [value for value in assignments if value]
    missing_assignments = [value for value in assignments if value not in output]
    record["assigned_readings"] = {"source_entries": len(assignments), "missing_entries": len(missing_assignments),
                                   "missing_examples": [value[:200] for value in missing_assignments[:3]]}
    if missing_assignments:
        record["diagnostics"].append("assigned_readings_missing")
    questions = []
    for question in scope.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," multiple-choice-question ")]'):
        options = []
        for label in question.xpath('.//label'):
            spans = label.xpath('.//span[contains(@class,"correctness-icon")]')
            answer = "correct" if any("correctness-icon-correct" in node.get("class", "") for node in spans) else "wrong" if spans else "unknown"
            for span in spans:
                span.drop_tree()
            wording = " ".join(label.text_content().split())
            options.append({"label": wording, "source_answer_key": answer, "label_retained": normalized_text(wording) in output})
        questions.append({"source_question_id": question.get("id"), "options": options})
    record["source_multiple_choice_questions"] = questions
    missing_options = sum(not option["label_retained"] for question in questions for option in question["options"])
    if missing_options:
        record["diagnostics"].append("multiple_choice_options_missing")
    record["multiple_choice_options_missing"] = missing_options
    numeric_headers = []
    for node in scope.xpath('.//h1|.//h2|.//h3|.//h4'):
        value = " ".join(node.text_content().split())
        if re.search(r"\b(?:lecture|chapter|session|question|exam)\b", value, re.I):
            numeric_headers.append(value)
    record["instructional_headings_missing"] = [value for value in numeric_headers if normalized_text(value) not in output]
    if record["instructional_headings_missing"]:
        record["diagnostics"].append("instructional_headings_missing")
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="docs/research/reparsed-samples.json")
    parser.add_argument("--output", default="docs/research/reviews/psychology.json")
    args = parser.parse_args()
    manifest = json.loads((ROOT / args.manifest).read_text(encoding="utf-8"))
    rows = [row for row in manifest["samples"] if in_scope(row)]
    results = []
    for row in rows:
        try:
            results.append(inspect(row))
        except Exception as exc:
            results.append({"id": row["id"], "status": "review_script_error", "error": f"{type(exc).__name__}: {exc}", "diagnostics": ["review_script_error"]})
    report = {
        "discipline": "psychology",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "manifest": args.manifest,
        "method": "Deterministic source-coverage checks on every matching row. Manual source comparison and PDF visual spots are recorded separately in psychology.md.",
        "summary": {"rows": len(results), "statuses": dict(Counter(row["status"] for row in results)),
                    "diagnostic_counts": dict(Counter(code for row in results for code in row["diagnostics"])),
                    "rows_with_diagnostics": sum(bool(row["diagnostics"]) for row in results)},
        "not_verified": ["Scientific currency or correctness of the teaching material", "Every diagram or every PDF page", "Video/audio content from link metadata alone"],
        "results": results,
    }
    path = ROOT / args.output
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous.get("model_manual_review"):
            report["model_manual_review"] = previous["model_manual_review"]
    manual = report.get("model_manual_review", {})
    report["coverage"] = {
        "deterministic_row_count": len(results),
        "manual_sample_ids": manual.get("html_samples", []) + [spot["id"] for spot in manual.get("pdf_visual_spots", [])],
        "pdf_visual_spots": manual.get("pdf_visual_spots", []),
        "all_pdf_pages_visually_reviewed": False,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
