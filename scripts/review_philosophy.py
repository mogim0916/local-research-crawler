"""Offline philosophy source comparison; no fetching or implementation mutation.

The report records deterministic coverage signals, not semantic certification.
Only docs/research/reviews/philosophy.json is written by this script.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urljoin, urlsplit

from lxml import html
from pypdf import PdfReader
from trafilatura.utils import decode_file

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs/research/reviews/philosophy.json"
MANUAL_SAMPLE_IDS = [
    "yale-phil181-home", "yale-phil-lecture-01", "yale-phil-lecture-03", "yale-phil-lecture-04",
    "corpus-a7dfcfdd34af5e", "corpus-e8b8aa0e9d237d", "corpus-03d68201b8596b",
    "corpus-0233d593f06e8e", "corpus-de82c2e68c5ecb", "corpus-96dc8f3fafe060",
    "corpus-286dbf6a1e510c", "corpus-df52c67ef3ddc9",
]


def text(node):
    return re.sub(r"\s+", " ", node.text_content()).strip()


def norm(value):
    # Ignore Markdown decoration, case and whitespace for text-coverage tests.
    # This intentionally does not establish quote punctuation or visual fidelity.
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"</?(?:sup|sub|span|div|p|em|strong|a|b|i|u|s|small|br)(?:\s[^>]*)?\s*/?>", "", value, flags=re.I)
    value = re.sub(r"(?m)^[ \t]*>[ \t]*\d+\.[ \t]+", "", value)
    return "".join(c.casefold() for c in unicodedata.normalize("NFKC", value) if c.isalnum())


def is_philosophy(row):
    value = row.get("original_url", "")
    return row.get("discipline") == "philosophy" or any(
        part in value for part in ("/philosophy/", "phil-181", "plato.stanford.edu", "iep.utm.edu", "philarchive.org", "philpapers.org")
    )


def compare_blocks(nodes, markdown):
    # Do not count a paragraph a second time when a selected list item already
    # contains that paragraph. Source order checks need disjoint DOM blocks.
    selected = set(nodes)
    nodes = [node for node in nodes if not any(parent in selected for parent in node.iterancestors())]
    values = [text(node) for node in nodes if text(node)]
    normalized = norm(markdown)
    missing = [(i + 1, value) for i, value in enumerate(values) if norm(value) not in normalized]
    cursor = 0
    ordered_missing = []
    for index, value in enumerate(values, 1):
        normalized_value = norm(value)
        found = normalized.find(normalized_value, cursor)
        if found < 0:
            ordered_missing.append(index)
        else:
            cursor = found + len(normalized_value)
    return {"source_count": len(values), "retained_count": len(values) - len(missing),
            "missing_count": len(missing), "missing_chars": sum(len(value) for _, value in missing),
            "missing_indices": [index for index, _ in missing],
            "ordered_retained_count": len(values) - len(ordered_missing),
            "ordered_missing_indices": ordered_missing,
            "missing_examples": [{"index": index, "chars": len(value), "excerpt": value[:96],
                                  "sha256": hashlib.sha256(value.encode()).hexdigest()}
                                 for index, value in missing[:3]]}


def issue(result, code, detail, severity="medium"):
    result["issues"].append({"code": code, "severity": severity, "detail": detail})


def html_checks(raw, page, row, result):
    tree = html.document_fromstring(decode_file(raw), parser=html.HTMLParser(no_network=True, recover=True))
    markdown = page.get("markdown", "")
    url = row.get("final_url") or row["original_url"]
    host = urlsplit(url).hostname or ""
    result["source_html_title"] = " ".join(tree.xpath("//title/text()"))
    result["explicit_meta_dates"] = [
        {"key": node.get("name") or node.get("property") or node.get("itemprop"), "value": node.get("content")}
        for node in tree.xpath("//head/meta[@content]")
        if any(word in (node.get("name") or node.get("property") or node.get("itemprop") or "").lower()
               for word in ("date", "time", "modified", "published"))
    ]
    result["copyright_years"] = re.findall(r"(?:©|Copyright|copyright)\s*(\d{4})", text(tree))
    if host == "oyc.yale.edu":
        result["template"] = "yale_lecture" if tree.xpath('//*[@id="inline_content"]') else "yale_course_home"
        transcripts = tree.xpath('//*[@id="inline_content"]')
        title_nodes = tree.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " session-full__title ")]')
        result["source_lecture_title"] = text(title_nodes[0]) if title_nodes else None
        if title_nodes and norm(text(title_nodes[0])) not in norm(page.get("title", "")):
            issue(result, "lecture_title_missing_in_metadata", text(title_nodes[0]))
        if transcripts:
            transcript = transcripts[0]
            paragraphs = transcript.xpath('.//p[not(descendant::p)]')
            content = [node for node in paragraphs if text(node) != "[end of transcript]" and not text(node).startswith("Chapter ")]
            result["transcript_paragraphs"] = compare_blocks(content, markdown)
            lines = markdown.splitlines()
            result["markdown_line_count"] = len(lines)
            result["longest_markdown_line"] = max(map(len, lines), default=0)
            flattened_lines = [line for line in lines if line.lstrip().startswith("|") and len(line) > 3000]
            result["transcript_flattened_into_layout_table"] = bool(
                content and any(norm(text(content[0])) in norm(line) for line in flattened_lines)
            )
            if result["transcript_flattened_into_layout_table"]:
                issue(result, "transcript_flattened_into_layout_table", result["longest_markdown_line"], "high")
            chapters = [node for node in transcript.xpath('.//strong|.//b|.//h2|.//h3|.//h4') if text(node).startswith("Chapter ")]
            result["transcript_chapters"] = compare_blocks(chapters, markdown)
            source_chapter_headings = [node for node in chapters if node.tag in {"h2", "h3", "h4"}]
            emitted_heading_text = "\n".join(line for line in lines if re.match(r"^#{1,6}\s", line))
            result["transcript_chapter_heading_structure"] = compare_blocks(source_chapter_headings, emitted_heading_text)
            speakers = [node for node in transcript.xpath('.//strong|.//b') if re.match(r"(?:Professor|Student).*:$", text(node))]
            result["speaker_labels"] = compare_blocks(speakers, markdown)
            quotation_nodes = [node for node in content if any(q in text(node) for q in ('"', '“', '”'))]
            result["quotation_paragraphs"] = compare_blocks(quotation_nodes, markdown)
            result["transcript_end_marker_retained"] = norm("end of transcript") in norm(markdown)
            if result["transcript_paragraphs"]["missing_count"]:
                issue(result, "transcript_paragraph_omission", result["transcript_paragraphs"]["missing_count"], "high")
            elif result["transcript_paragraphs"]["ordered_missing_indices"]:
                issue(result, "transcript_order_or_multiplicity_changed", result["transcript_paragraphs"]["ordered_missing_indices"], "high")
            if result["transcript_chapters"]["missing_count"]:
                issue(result, "chapter_timestamp_omission", result["transcript_chapters"]["missing_count"])
            if result["transcript_chapter_heading_structure"]["missing_count"]:
                issue(result, "chapter_heading_structure_lost", result["transcript_chapter_heading_structure"]["missing_count"])
            professor_labels = sorted(set(text(node) for node in speakers if text(node).startswith("Professor")))
            result["source_professor_labels"] = professor_labels
            if professor_labels and not page.get("authors") and not page.get("instructors"):
                issue(result, "instructor_not_structured", professor_labels, "informational")
        assignment = tree.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " field--name-field-session-assignment ")]')
        assignment_nodes = [node for scope in assignment for node in scope.xpath('.//p[not(descendant::p)]|.//li[not(descendant::li)]')]
        result["assignment_blocks"] = compare_blocks(assignment_nodes, markdown)
        result["source_has_assignment_heading"] = bool(assignment_nodes and tree.xpath('//h2[normalize-space(.)="Assignment"]'))
        result["assignment_heading_retained"] = bool(re.search(r"^#{1,6}\s+Assignment\s*$", markdown, re.M))
        if result["source_has_assignment_heading"] and not result["assignment_heading_retained"]:
            issue(result, "assignment_heading_lost", "Source labels these readings as Assignment; output does not retain that heading.", "low")
        if result["assignment_blocks"]["missing_count"]:
            issue(result, "assigned_reading_omission", result["assignment_blocks"]["missing_count"], "high")
        resources = tree.xpath('//*[contains(concat(" ", normalize-space(@class), " "), " view-session-resource-files ")]//a[@href]')
        emitted_resources = {unquote(item.get("url", "")): item.get("label", "") for item in page.get("resources", [])}
        emitted_links = {unquote(value) for value in page.get("links", [])}
        result["yale_resources"] = []
        for node in resources:
            href = unquote(urljoin(url, node.get("href")))
            label = text(node)
            result["yale_resources"].append({"label": label, "url": href,
                "in_link_inventory": href in emitted_links,
                "in_named_resource_or_markdown": href in emitted_resources or (href in unquote(markdown) and norm(label) in norm(markdown))})
        missing = [item for item in result["yale_resources"] if not item["in_named_resource_or_markdown"]]
        if missing:
            issue(result, "named_resource_context_missing", missing)
        result["course_recording_statements"] = [match.group() for match in re.finditer(r"[^.]{0,100}recorded[^.]{0,100}\.", text(tree), re.I)]
        if not transcripts:
            # Explicit course syllabus fields, not the first article wrapper.
            scopes = tree.xpath('//*[@id="quicktabs-tabpage-course_quicktabs-0" or @id="quicktabs-tabpage-course_quicktabs-1"]')
            nodes = [node for scope in scopes for node in scope.xpath('.//p[not(descendant::p)]|.//li[not(descendant::li)]')]
            result["syllabus_blocks"] = compare_blocks(nodes, markdown)
            if result["syllabus_blocks"]["missing_count"]:
                issue(result, "syllabus_omission", result["syllabus_blocks"]["missing_count"], "high")
            sessions = tree.xpath('//*[@id="quicktabs-tabpage-course_quicktabs-2"]//a[contains(@href,"/lecture-")]')
            result["session_titles"] = compare_blocks(sessions, markdown)
            if result["session_titles"]["missing_count"]:
                issue(result, "session_title_omission", result["session_titles"]["missing_count"])
    else:
        result["template"] = "sep" if host == "plato.stanford.edu" else "iep" if host == "iep.utm.edu" else "other_philosophy_html"
        selectors = ['//*[@id="main-text"]', '//*[@id="article"]', '//*[contains(concat(" ",normalize-space(@class)," ")," entry-content ")]', "//article", "//main", "//body"]
        for selector in selectors:
            scopes = tree.xpath(selector)
            if scopes:
                scope = scopes[0]
                result["content_scope"] = selector
                break
        else:
            scope = tree
            result["content_scope"] = "document"
        headings = scope.xpath('.//h1|.//h2|.//h3|.//h4|.//h5|.//h6')
        result["section_headings"] = compare_blocks(headings, markdown)
        paragraphs = scope.xpath('.//p[not(descendant::p)]|.//li[not(descendant::li)]|.//blockquote[not(descendant::p)]')
        result["argument_blocks"] = compare_blocks(paragraphs, markdown)
        result["quotations"] = compare_blocks(scope.xpath('.//blockquote'), markdown)
        note_scopes = [scope]
        if result["template"] == "sep":
            preambles = tree.xpath('//*[@id="preamble"]')
            note_scopes += preambles
            result["preamble_blocks"] = compare_blocks([n for s in preambles for n in s.xpath('.//p[not(descendant::p)]')], markdown)
            bibliography = tree.xpath('//*[@id="bibliography"]')
            result["bibliography_entries"] = compare_blocks([n for s in bibliography for n in s.xpath('.//li[not(descendant::li)]|.//p[not(descendant::p)]')], markdown)
            if result["preamble_blocks"]["missing_count"]:
                issue(result, "preamble_omission_signal", result["preamble_blocks"]["missing_count"], "high")
            if result["bibliography_entries"]["missing_count"]:
                issue(result, "bibliography_omission_signal", result["bibliography_entries"]["missing_count"], "high")
            source_authors = tree.xpath('//meta[@name="citation_author"]/@content')
            result["source_citation_authors"] = source_authors
            if set(source_authors) != set(page.get("authors", [])):
                issue(result, "citation_author_mismatch", {"source": source_authors, "output": page.get("authors")})
        result["footnote_anchors"] = [{"label": text(n), "href": urljoin(url, n.get("href")),
                                       "target_preserved_in_markdown": urljoin(url, n.get("href")) in markdown}
                                      for s in note_scopes for n in s.xpath('.//a[@href]')
                                      if re.search(r"(?:notes\.html|#(?:note|foot|fn)[-\d])", n.get("href", ""), re.I)]
        missing_notes = [n for n in result["footnote_anchors"] if not n["target_preserved_in_markdown"]]
        if missing_notes:
            issue(result, "footnote_target_loss", len(missing_notes), "high")
        result["visible_dates"] = [text(n) for n in tree.xpath('//*[@id="pubinfo"]|//*[contains(@class,"pubinfo")]')]
        result["visible_dates_retained"] = all(norm(value) in norm(markdown) for value in result["visible_dates"])
        if not result["visible_dates_retained"]:
            issue(result, "publication_revision_statement_loss", result["visible_dates"])
        if result["argument_blocks"]["missing_count"]:
            issue(result, "argument_block_omission_signal", result["argument_blocks"]["missing_count"], "high")
        if result["section_headings"]["missing_count"]:
            issue(result, "section_heading_omission", result["section_headings"]["missing_count"])
    if page.get("published_at") and not page.get("date_provenance"):
        issue(result, "publication_date_without_source_evidence", page["published_at"])


def inspect(row):
    result = {"id": row["id"], "url": row["original_url"], "collection_status": row.get("status"), "issues": [],
              "source_kind": "captured_real_document", "diagnostic_is_model_semantic_review": False}
    if not row.get("raw_path") or not row.get("output_path"):
        result.update(status="unavailable", error=row.get("error"), raw_path=row.get("raw_path"), output_path=row.get("output_path"))
        return result
    raw_path = ROOT / row["raw_path"]
    output_path = ROOT / row["output_path"]
    raw = raw_path.read_bytes()
    page = json.loads(output_path.read_text("utf-8"))
    markdown = page.get("markdown", "")
    result.update(status="compared", raw_path=row["raw_path"], output_path=row["output_path"],
                  raw_sha256=hashlib.sha256(raw).hexdigest(), content_chars=len(markdown),
                  normalized_text_sha256=hashlib.sha256(norm(markdown).encode()).hexdigest(),
                  title=page.get("title"), authors=page.get("authors"), published_at=page.get("published_at"),
                  date_provenance=page.get("date_provenance"), engine=page.get("engine"),
                  quality=page.get("quality"), warnings=page.get("warnings", []))
    if row.get("raw_sha256") and row["raw_sha256"] != result["raw_sha256"]:
        issue(result, "raw_hash_mismatch", row["raw_sha256"], "high")
    if not markdown.strip():
        issue(result, "empty_text", len(markdown), "high")
    if raw.startswith(b"%PDF-"):
        reader = PdfReader(raw_path)
        page_numbers = [int(v) for v in re.findall(r"^## Page (\d+)\s*$", markdown, re.M)]
        result.update(template="philosophy_pdf", pdf_page_count=len(reader.pages),
                      page_markers=page_numbers, missing_page_markers=sorted(set(range(1, len(reader.pages) + 1)) - set(page_numbers)),
                      pdf_visual_reviewed_by_script=False)
        if result["missing_page_markers"]:
            issue(result, "pdf_missing_page_markers", result["missing_page_markers"])
    else:
        html_checks(raw, page, row, result)
    baseline_path = row.get("original_output_path")
    if baseline_path and (ROOT / baseline_path).exists():
        baseline = json.loads((ROOT / baseline_path).read_text("utf-8"))
        result["baseline"] = {"path": baseline_path, "content_chars": len(baseline.get("markdown", "")),
                              "published_at": baseline.get("published_at"), "title": baseline.get("title")}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="docs/research/reparsed-samples.json")
    args = parser.parse_args()
    manifest_path = ROOT / args.manifest
    manifest = json.loads(manifest_path.read_text("utf-8"))
    results = []
    for row in manifest["samples"]:
        if not is_philosophy(row):
            continue
        try:
            results.append(inspect(row))
        except Exception as exc:
            results.append({"id": row["id"], "url": row["original_url"], "status": "comparison_error", "issues": [
                {"code": "comparison_error", "severity": "high", "detail": f"{type(exc).__name__}: {exc}"}]})
    report = {"reviewed_at": datetime.now(timezone.utc).isoformat(), "manifest": args.manifest,
              "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
              "extraction_revision_sha256": manifest.get("extraction_revision_sha256"),
              "discipline": "philosophy_ethics", "network_requests_by_reviewer": 0,
              "method": "Every matching captured row compared offline. Normalized full text containment checks, not lead-only sampling. Case/whitespace/Markdown punctuation ignored. No visual or semantic certification by script.",
              "coverage": {"deterministic_row_count": len(results),
                           "manual_sample_ids": [sample_id for sample_id in MANUAL_SAMPLE_IDS if any(r["id"] == sample_id for r in results)],
                           "manual_scope": "Source templates, DOM/output evidence and anomaly resolution; not full semantic close reading of every listed document.",
                           "pdf_visual_spots": [], "all_pdf_pages_visually_reviewed": False},
              "summary": {"matching_rows": len(results), "statuses": dict(Counter(r["status"] for r in results)),
                          "templates": dict(Counter(r.get("template", "unavailable") for r in results)),
                          "issue_counts": dict(Counter(i["code"] for r in results for i in r["issues"])),
                          "high_or_medium_issue_count": sum(i["severity"] in {"high", "medium"} for r in results for i in r["issues"]),
                          "low_severity_issue_count": sum(i["severity"] == "low" for r in results for i in r["issues"]),
                          "informational_issue_count": sum(i["severity"] == "informational" for r in results for i in r["issues"]),
                          "unique_raw_hashes": len({r["raw_sha256"] for r in results if r.get("raw_sha256")}),
                          "unique_text_hashes": len({r["normalized_text_sha256"] for r in results if r.get("normalized_text_sha256")})},
              "samples": results}
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
