"""Offline education diagnostics. Signals need model adjudication, not a quality score.

Reads captured source bytes only and writes the education review JSON. The
publication/content fields are never rewritten by this reviewer.
"""

from __future__ import annotations

import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit

from lxml import html
from pypdf import PdfReader
from trafilatura.utils import decode_file

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/research/reviews/education.json"
SUPPORT_IDS = {
    "mit-psychology-home", "mit-psych-lecture-01", "mit-psych-lecture-02",
    "mit-psych-lecture-03", "yale-psyc110-home", "yale-phil181-home",
    "yale-psych-lecture-01", "mit-python-content-01", "mit-python-content-02",
    "mit-python-content-03", "mit-python-content-04", "mit-linear-content-01",
}


def norm(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def scope_for(tree, url: str):
    host = urlsplit(url).hostname or ""
    if host.endswith("cmu.edu"):
        selectors = [('//*[@id="content"]', "cmu:#content")]
    elif host == "ocw.mit.edu":
        selectors = [(f'//*[@id="{key}"]', f"mit:#{key}") for key in
                     ("course-content-section", "expanded-description", "course-description", "course-main-content")]
    elif host == "oyc.yale.edu":
        selectors = [("//main", "yale:main")]
    else:
        selectors = [("//main", "generic:main"), ("//article", "generic:article")]
    selectors += [("//body", "generic:body")]
    for selector, label in selectors:
        nodes = tree.xpath(selector)
        if nodes:
            scope = copy.deepcopy(nodes[0])
            for node in list(scope.xpath('.//script|.//style|.//nav|.//footer|.//*[@id="footer-grid"]|.//*[contains(@class,"breadcrumbs")]')):
                if node.getparent() is not None:
                    node.drop_tree()
            return scope, label
    return copy.deepcopy(tree), "generic:document"


def inspect(row: dict) -> dict:
    result = {key: row.get(key) for key in ("id", "original_url", "discipline", "status", "raw_path", "output_path")}
    result["scope_role"] = "education_bucket" if row.get("discipline") == "education" else "cross_template_pedagogy"
    result["diagnostic_only"] = True
    result["flags"] = []
    if not row.get("raw_path"):
        result.update(check_status="source_unavailable", error=row.get("error"))
        return result
    raw = (ROOT / row["raw_path"]).read_bytes()
    result["raw_hash_matches_manifest"] = hashlib.sha256(raw).hexdigest() == row.get("raw_sha256")
    if not result["raw_hash_matches_manifest"]:
        result["flags"].append("raw_hash_mismatch")
    if raw.startswith(b"%PDF"):
        reader = PdfReader(ROOT / row["raw_path"])
        if not row.get("output_path"):
            result.update(check_status="pdf_captured_without_extraction", error=row.get("error"),
                          source_page_count=len(reader.pages),
                          extracted_characters_by_page=[len(p.extract_text() or "") for p in reader.pages],
                          raster_image_count_by_page=[len(p.images) for p in reader.pages])
            return result
        page = json.loads((ROOT / row["output_path"]).read_text(encoding="utf-8-sig")) if row.get("output_path") else {}
        md = page.get("markdown", "")
        markers = [int(x) for x in re.findall(r"^## Page (\d+)\s*$", md, re.M)]
        result.update(check_status="pdf_diagnosed", title=page.get("title"), published_at=page.get("published_at"),
                      date_provenance=page.get("date_provenance"), warnings=page.get("warnings", []),
                      source_page_count=len(reader.pages), output_page_markers=markers,
                      missing_page_markers=sorted(set(range(1, len(reader.pages) + 1)) - set(markers)),
                      source_metadata={str(key): str(value) for key, value in (reader.metadata or {}).items()},
                      output_sha256=hashlib.sha256((ROOT / row["output_path"]).read_bytes()).hexdigest(),
                      visual_layout_verified_by_diagnostic=False)
        if result["missing_page_markers"]:
            result["flags"].append("pdf_page_text_missing")
        return result
    tree = html.document_fromstring(decode_file(raw), parser=html.HTMLParser(no_network=True))
    result["raw_title"] = " ".join(tree.xpath('//title/text()')).strip()
    if result["raw_title"].casefold() == "web login service" or urlsplit(row.get("final_url", "")).hostname == "login.cmu.edu":
        result["flags"].append("access_interstitial_not_requested_content")
    if not row.get("output_path") or row.get("status") not in {"success", "reprocessed"}:
        result.update(check_status="captured_without_extraction", error=row.get("error"),
                      raw_text_excerpt=" ".join(tree.text_content().split())[:750])
        return result
    page = json.loads((ROOT / row["output_path"]).read_text(encoding="utf-8-sig"))
    md = page.get("markdown", "")
    # Strip Markdown destinations before checking contiguous source-word anchors.
    md_plain = re.sub(r"\]\([^\n]*?\)", "]", md)
    output_text = norm(md_plain)
    scope, label = scope_for(tree, row.get("final_url") or row["original_url"])
    result.update(check_status="diagnosed", source_scope=label, title=page.get("title"),
                  published_at=page.get("published_at"), date_provenance=page.get("date_provenance"),
                  content_chars=len(md), engine=page.get("engine"), warnings=page.get("warnings", []),
                  raw_sha256=hashlib.sha256(raw).hexdigest(),
                  output_sha256=hashlib.sha256((ROOT / row["output_path"]).read_bytes()).hexdigest())
    if page.get("published_at") and not page.get("date_provenance"):
        result["flags"].append("date_requires_provenance")
    if not md.strip():
        result["flags"].append("empty_success")
    headings = list(dict.fromkeys(" ".join(" ".join(x.itertext()).split()) for x in scope.xpath('.//h1|.//h2|.//h3|.//h4') if x.text_content().strip()))
    result["headings"] = {"expected": headings, "missing": [x for x in headings if norm(x) not in output_text and norm(x) not in norm(page.get("title", ""))]}
    if result["headings"]["missing"]:
        result["flags"].append("heading_omission_candidate")
    # Every substantive source block is tested; no random paragraph sampling.
    anchors = []
    for node in scope.xpath('.//p|.//li[not(.//li)]|.//td[not(.//p) and not(.//li)]'):
        words = norm(" ".join(node.itertext())).split()
        if len(words) < 8:
            continue
        fragments = [" ".join(words[:min(12, len(words))]), " ".join(words[-min(12, len(words)):])]
        if len(words) > 36:
            mid = len(words) // 2
            fragments.append(" ".join(words[mid:mid + 12]))
        for fragment in fragments:
            if fragment not in anchors:
                anchors.append(fragment)
    result["text_anchors"] = {"tested": len(anchors), "missing": [x for x in anchors if x not in output_text]}
    if result["text_anchors"]["missing"]:
        result["flags"].append("text_omission_candidate")
    destinations = unquote(md.replace("\\_", "_").replace("&amp;", "&"))
    resource_urls = {unquote(x.get("url", "")) for x in page.get("resources", []) if isinstance(x, dict)}
    meaningful_links = []
    seen_links = set()
    for link in scope.xpath('.//a[@href]'):
        href = link.get("href", "")
        label_text = " ".join(" ".join(link.itertext()).split())
        if not label_text or norm(label_text) in {"previous", "next", "previous session", "next session"} or href.startswith(("#", "mailto:", "javascript:")):
            continue
        absolute = urljoin(row.get("final_url") or row["original_url"], href)
        if not absolute.startswith(("http://", "https://")) or (absolute, label_text) in seen_links:
            continue
        seen_links.add((absolute, label_text))
        meaningful_links.append({"label": label_text, "url": absolute,
                                 "label_in_markdown": norm(label_text) in output_text,
                                 "destination_in_markdown_or_resources": unquote(absolute) in destinations or unquote(absolute) in resource_urls})
    result["learning_links"] = {"tested": len(meaningful_links), "missing": [x for x in meaningful_links if not x["label_in_markdown"] or not x["destination_in_markdown_or_resources"]]}
    if result["learning_links"]["missing"]:
        result["flags"].append("link_context_omission_candidate")
    images = []
    actual_images = page.get("images", [])
    for node in scope.xpath('.//img[@src]'):
        src = urljoin(row.get("final_url") or row["original_url"], node.get("src"))
        if "creativecommons.org" in src:
            continue
        expected_alt = node.get("alt", "")
        matched = [x for x in actual_images if isinstance(x, dict) and unquote(x.get("src", x.get("url", ""))) == unquote(src)]
        images.append({"src": src, "alt": expected_alt, "metadata_retained": bool(matched),
                       "alt_retained": any(x.get("alt") == expected_alt for x in matched),
                       "markdown_reference": unquote(src) in unquote(md)})
    result["images"] = images
    if any(not x["metadata_retained"] and not x["markdown_reference"] for x in images):
        result["flags"].append("image_reference_loss_candidate")
    choices = []
    for node in scope.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," multiple-choice-question ")]'):
        options = []
        for option in node.xpath('.//label'):
            clean = copy.deepcopy(option)
            for icon in list(clean.xpath('.//span[contains(@class,"correctness-icon")]')):
                icon.drop_tree()
            value = " ".join(clean.text_content().split())
            options.append({"text": value, "present": norm(value) in output_text,
                            "source_correct": bool(option.xpath('.//*[contains(@class,"correctness-icon-correct")]'))})
        choices.append({"id": node.get("id"), "options": options})
    result["multiple_choice_activities"] = choices
    if any(not option["present"] for group in choices for option in group["options"]):
        result["flags"].append("activity_options_missing")
    result["date_metadata_in_raw"] = [{"key": x.get("name") or x.get("property"), "value": x.get("content")}
                                      for x in tree.xpath('//meta[@content]') if any(term in (x.get("name", "") + x.get("property", "")).lower() for term in ("date", "published", "modified"))]
    result["source_is_staff_bio"] = "/teaching/aboutus/" in row["original_url"] and not row["original_url"].endswith("/index.html")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="docs/research/crawl-samples.json")
    parser.add_argument("--label", default="captured_outputs")
    args = parser.parse_args()
    data = json.loads((ROOT / args.manifest).read_text(encoding="utf-8-sig"))
    selected = [row for row in data["samples"] if row.get("discipline") == "education" or row.get("id") in SUPPORT_IDS or row.get("id", "").startswith("cmu-") or row.get("id", "").startswith("openlearn-")]
    rows = []
    for row in selected:
        try:
            rows.append(inspect(row))
        except Exception as exc:
            rows.append({"id": row.get("id"), "check_status": "diagnostic_error", "error": f"{type(exc).__name__}: {exc}"})
    run = {"generated_at": datetime.now(timezone.utc).isoformat(), "manifest": args.manifest,
           "manifest_rows_at_read": len(data["samples"]), "selected_rows": len(rows),
           "education_bucket_rows": sum(x.get("discipline") == "education" for x in selected),
           "statuses": dict(Counter(x["check_status"] for x in rows)),
           "flags": dict(Counter(f for x in rows for f in x.get("flags", []))), "rows": rows}
    report = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {"reviewer": "education_learning_science_pedagogy", "model_review": {"status": "in_progress"}, "diagnostic_runs": {}}
    report["diagnostic_runs"][args.label] = run
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in run.items() if key != "rows"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
