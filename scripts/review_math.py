"""Read-only raw/extracted mathematics diagnostics; writes only its review JSON.

This is an integrity/coverage screen, not a mathematical correctness oracle.
Run again after the collection/reparse manifests grow. Network is never used.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/research/crawl-samples.json"
OUTPUT = ROOT / "docs/research/reviews/mathematics.json"
BUCKET = re.compile(r"/courses/18-|cs229|aimlcs229|(?:^|[/_-])(?:statistics|probability|calculus|algebra)(?:[/_.-]|$)", re.I)
REPLACEMENT = "\ufffd"
SPACE = re.compile(r"\s+")


def norm(value):
    return SPACE.sub(" ", value).strip()


def plain_markdown(value):
    value = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"</?[A-Za-z][^>]*>", "", value)
    value = re.sub(r"[`*#\\|]", "", value)
    return html.unescape(value)


def compact(value):
    return SPACE.sub("", value)


def text_metrics(document):
    text = document.get("markdown", "")
    return {
        "engine": document.get("engine"),
        "characters": len(text),
        "replacement_characters": text.count(REPLACEMENT),
        "control_characters": sum(ord(c) < 32 and c not in "\n\r\t" for c in text),
        "a_macron_characters": text.count("\u0100"),
        "warnings": document.get("warnings", []),
        "quality": document.get("quality"),
        "published_at": document.get("published_at"),
        "date_provenance": document.get("date_provenance"),
        "authors": document.get("authors"),
        "author_provenance": document.get("author_provenance"),
        "image_count": len(document.get("images", [])),
        "resource_count": len(document.get("resources", [])),
        "page_markers": [int(v) for v in re.findall(r"^## Page (\d+)\s*$", text, re.M)],
    }


def html_source(data, url):
    soup = BeautifulSoup(data, "lxml")
    content = soup.select_one("#course-content-section")
    template = "mit-ocw-section" if content else None
    if content is None and "/courses/" in url and "/resources/" in url and soup.select_one(".resource-page-container"):
        content = soup.select_one(".resource-page-container")
        template = "mit-ocw-resource"
    if content is None and soup.select_one("#course-main-content"):
        content = soup.select_one("#course-main-content")
        template = "mit-ocw-home"
    if content is None and "see.stanford.edu/Course/" in url:
        content = BeautifulSoup("<section></section>", "lxml").section
        for selector in (".page-title", "#course-details", "#course-sessions"):
            match = soup.select_one(selector)
            if match:
                content.append(match)
        template = "stanford-see-course"
    if content is None and "cs229.stanford.edu" in url and soup.select_one("#info"):
        content = soup.select_one("#info")
        template = "stanford-cs229-course"
    if content is None:
        content = soup.find("article") or soup.find("main") or soup.body or soup
        template = "stanford-transcript" if "/transcripts/" in url else "generic"
    math_script_count = len(content.select("script[type^='math/']"))
    for tag in content.select("script,style,nav,footer,#collapsed-description,[data-search-variant='learn']"):
        tag.decompose()
    anchors = []
    for a in content.select("a[href]"):
        href = a.get("href", "")
        label = norm(a.get_text(" ", strip=True))
        if href.startswith(("#", "javascript:", "mailto:")) or not label:
            continue
        if label in {"Previous", "Next", "Read More", "Read Less"}:
            continue
        anchors.append({"url": urljoin(url, href), "label": label})
    images = []
    for im in content.select("img"):
        alt = norm(im.get("alt", ""))
        src = im.get("src") or im.get("data-src") or ""
        if (not src or im.get("aria-hidden") == "true" or im.get("role") == "presentation"
                or "/static_shared/" in src or re.search(r"logo|icon|avatar|social", alt, re.I)
                or re.search(r"/(?:icons?|logos?|avatars?|social|instructors)/", src, re.I)):
            continue
        images.append({"src": urljoin(url, src), "alt": alt})
    headings = [norm(h.get_text(" ", strip=True)) for h in content.select("h1,h2,h3,h4,h5,h6")]
    table_cells = [norm(c.get_text(" ", strip=True)) for c in content.select("td,th")]
    scripts = [{"tag": t.name, "value": t.get_text(), "context": t.parent.get_text(" ", strip=True)[:300]}
               for t in content.select("sup,sub") if t.get_text(strip=True) not in {"th", "nd", "rd", "st"}]
    return {
        "template": template,
        "content_text_characters": len(content.get_text(" ", strip=True)),
        "headings": headings,
        "anchors": anchors,
        "images": images,
        "table_count": len(content.select("table")),
        "table_cell_count": len(table_cells),
        "table_cells": table_cells,
        "super_subscripts": scripts,
        "mathml_count": len(content.select("math")),
        "math_script_count": math_script_count,
        "raw_standalone_nbsp_bytes": len(re.findall(rb"(?<!\xc2)\xa0", data)),
    }


def html_compare(source, document):
    text = document.get("markdown", "")
    normalized = norm(plain_markdown(text))
    compact_text = compact(normalized)
    image_urls = {i.get("src") for i in document.get("images", [])}
    link_urls = set(document.get("links", []))
    resource_urls = {r.get("url") for r in document.get("resources", [])}
    anchors = source["anchors"]
    missing = [a for a in anchors if a["url"] not in text]
    return {
        "source_content_characters": source["content_text_characters"],
        "missing_headings": [h for h in source["headings"] if h and h not in normalized],
        "content_anchor_count": len(anchors),
        "content_anchors_missing_from_markdown": missing,
        "content_anchors_missing_everywhere": [a for a in missing if a["url"] not in link_urls | resource_urls],
        "source_figure_count": len(source["images"]),
        "source_figures_missing_provenance": [i for i in source["images"] if i["src"] not in image_urls and i["src"] not in text],
        "source_table_count": source["table_count"],
        "source_table_cell_count": source["table_cell_count"],
        "table_cell_text_missing": [c[:250] for c in source["table_cells"] if len(c) > 8 and compact(c) not in compact_text],
        "source_mathml_count": source["mathml_count"],
        "source_math_script_count": source["math_script_count"],
        "raw_standalone_nbsp_bytes": source["raw_standalone_nbsp_bytes"],
        "source_nonordinal_super_subscripts": source["super_subscripts"],
        "output_explicit_super_subscript_markup": len(re.findall(r"<(?:sup|sub)>|\^\{|_\{", text)),
    }


def pdf_compare(data, document):
    from io import BytesIO
    reader = PdfReader(BytesIO(data))
    count = len(reader.pages)
    markers = text_metrics(document)["page_markers"]
    text = document.get("markdown", "")
    parts = re.split(r"^## Page (\d+)\s*\n", text, flags=re.M)
    page_stats = []
    for i in range(1, len(parts), 2):
        page_text = parts[i + 1]
        page_stats.append({"page": int(parts[i]), "characters": len(page_text.strip()),
                           "replacement_characters": page_text.count(REPLACEMENT),
                           "control_characters": sum(ord(c) < 32 and c not in "\n\r\t" for c in page_text)})
    return {
        "raw_page_count": count,
        "declared_page_count": document.get("page_count"),
        "missing_page_markers": sorted(set(range(1, count + 1)) - set(markers)),
        "extra_page_markers": sorted(set(markers) - set(range(1, count + 1))),
        "duplicate_page_markers": sorted(k for k, v in Counter(markers).items() if v > 1),
        "page_statistics": page_stats,
        "body_figure_mentions": len(re.findall(r"\b(?:Figure|Fig\.)\s*\d", text)),
        "body_table_mentions": len(re.findall(r"\bTable\s*\d", text)),
        "visual_pages_reviewed": [],
        "layout_fidelity": "not_verified_by_diagnostic",
    }


def load_document(path):
    return json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else None


def main():
    manifest_data = MANIFEST.read_bytes()
    manifest = json.loads(manifest_data)
    replay_manifest_path = ROOT / "docs/research/reparsed-samples.json"
    replay_manifest_data = replay_manifest_path.read_bytes() if replay_manifest_path.exists() else None
    replay_manifest = json.loads(replay_manifest_data) if replay_manifest_data else {}
    replay_by_id = {r["id"]: r for r in replay_manifest.get("samples", [])}
    current_revision = hashlib.sha256(b"".join((ROOT / "src/local_crawler" / n).read_bytes()
                                              for n in ("service.py", "extraction.py", "documents.py"))).hexdigest()
    rows = []
    for sample in manifest["samples"]:
        url = sample.get("original_url", "")
        if sample.get("discipline") not in {"mathematics", "statistics"} and not BUCKET.search(url):
            continue
        raw_path = ROOT / sample["raw_path"] if sample.get("raw_path") else None
        data = raw_path.read_bytes() if raw_path and raw_path.exists() else None
        baseline_path = ROOT / sample["output_path"] if sample.get("output_path") else None
        replay_record = replay_by_id.get(sample["id"], {})
        replay_path = (ROOT / replay_record["output_path"] if replay_record.get("output_path") else
                       None if replay_manifest else ROOT / "data/quality-reparsed" / (sample["id"] + ".json"))
        baseline = load_document(baseline_path)
        replay = load_document(replay_path)
        row = {"id": sample["id"], "url": url, "status": sample.get("status"),
               "declared_discipline": sample.get("discipline"), "collector_run": sample.get("collector_run"),
               "capture_phase": "expanded_integrated_extractor" if sample["id"].startswith("corpus-") else "legacy_baseline",
               "raw_path": sample.get("raw_path"), "baseline_path": sample.get("output_path"),
               "reparse_path": replay_path.relative_to(ROOT).as_posix() if replay else None,
               "reparse_status": replay_record.get("reparse_status"), "reparse_error": replay_record.get("error"),
               "reparse_output_sha256_matches_manifest": hashlib.sha256(replay_path.read_bytes()).hexdigest() == replay_record.get("output_sha256") if replay else None,
               "reparse_raw_sha256_matches_capture": replay_record.get("raw_sha256") == sample.get("raw_sha256") if replay_record else None,
               "raw_sha256_matches_manifest": hashlib.sha256(data).hexdigest() == sample.get("raw_sha256") if data else None,
               "raw_sha256": hashlib.sha256(data).hexdigest() if data else None,
               "error": sample.get("error"), "template": None}
        is_pdf = bool(data and data.startswith(b"%PDF-"))
        is_html = bool(data and ("html" in sample.get("content_type", "") or raw_path.suffix == ".html"))
        source = html_source(data, url) if is_html else None
        row["template"] = (source["template"] if source else
                           "pdf-transcript" if is_pdf and "/transcripts/" in url else
                           "pdf-notes" if is_pdf else "plain-text" if data else "unavailable")
        for label, document in (("baseline", baseline), ("reparse", replay)):
            if document is None:
                row[label] = None
                continue
            result = text_metrics(document)
            if source:
                result["source_comparison"] = html_compare(source, document)
            if is_pdf:
                result["pdf_comparison"] = pdf_compare(data, document)
            if row["template"] == "plain-text":
                result["raw_exact_text_match"] = data.decode("utf-8-sig").strip() == document.get("markdown", "").strip()
            row[label] = result
        rows.append(row)
    previous = load_document(OUTPUT) or {}
    manual_scope = previous.get("manual_review_scope", [])
    scope_by_id = {s["id"]: s for s in manual_scope}
    for row in rows:
        for label in ("baseline", "reparse"):
            result = row.get(label)
            if result and result.get("pdf_comparison"):
                result["pdf_comparison"]["visual_pages_reviewed"] = scope_by_id.get(row["id"], {}).get("visual_pages", [])
    manual_ids = list(dict.fromkeys(s["id"] for s in manual_scope))
    spots = [{"id": s["id"], "physical_pages": s["visual_pages"]}
             for s in manual_scope if s.get("visual_pages")]
    review = {
        "reviewer": "mathematics/statistics", "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": previous.get("status", "in_progress"), "corpus_manifest": MANIFEST.relative_to(ROOT).as_posix(),
        "corpus_manifest_sha256": hashlib.sha256(manifest_data).hexdigest(),
        "corpus_total_rows": len(manifest["samples"]), "bucket_rows": len(rows),
        "selection": "discipline mathematics/statistics OR URL regexp: " + BUCKET.pattern,
        "collection_runs": manifest.get("collection_runs", []),
        "reparse_manifest": replay_manifest_path.relative_to(ROOT).as_posix() if replay_manifest else None,
        "reparse_manifest_sha256": hashlib.sha256(replay_manifest_data).hexdigest() if replay_manifest_data else None,
        "reparse_processed_at": replay_manifest.get("reprocessed_at"),
        "reparse_extraction_revision_sha256": replay_manifest.get("extraction_revision_sha256"),
        "current_parser_revision_sha256": current_revision,
        "revision_definition": "SHA256 of concatenated bytes in order service.py, extraction.py, documents.py (same as replay script).",
        "reparse_revision_matches_current": current_revision == replay_manifest.get("extraction_revision_sha256"),
        "baseline_semantics": "baseline means the immutable original capture for each row; legacy_baseline predates fixes, while expanded_integrated_extractor rows used the recorded collection-run parser hash. reparse is a later local replay of the same bytes.",
        "method": "All selected rows: hash, extraction status, control/replacement symbols, scoped HTML heading/link/image/table comparisons, PDF page-marker coverage. No network. Findings and visual review scopes below are manual and distinct from diagnostics.",
        "warning": "A successful fetch or nonempty extraction is not mathematical fidelity. Missing-anchor diagnostics are candidates; metadata and Markdown formatting must be inspected manually. No statistical inference beyond this convenience corpus is justified.",
        "counts": {"status": dict(Counter(r["status"] for r in rows)), "template": dict(Counter(r["template"] for r in rows)),
                   "reparse_status": dict(Counter(r.get("reparse_status") or "not_manifested" for r in rows)),
                   "reparsed": sum(r["reparse"] is not None for r in rows)},
        "manual_findings": previous.get("manual_findings", []),
        "manual_review_scope": manual_scope,
        "reviewed_sample_ids": manual_ids,
        "coverage": {"deterministic_row_count": len(rows), "manual_sample_ids": manual_ids,
                     "pdf_visual_spots": spots, "pdf_visual_document_count": len(spots),
                     "pdf_visual_page_count": sum(len(s["physical_pages"]) for s in spots),
                     "all_pdf_pages_visually_reviewed": False,
                     "successful_pdf_document_count": sum(bool(r.get("baseline", {}) and r["baseline"].get("pdf_comparison")) for r in rows),
                     "successful_pdf_physical_page_count": sum(r["baseline"].get("pdf_comparison", {}).get("raw_page_count", 0) for r in rows if r["baseline"])},
        "known_limits": previous.get("known_limits", []),
        "final_recheck": previous.get("final_recheck"),
        "rows": rows,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: review[k] for k in ("corpus_total_rows", "bucket_rows", "counts")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
