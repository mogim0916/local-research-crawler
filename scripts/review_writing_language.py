"""Offline writing/language source fidelity diagnostics (no network or production writes).

The checks compare captured HTML with saved extraction. They are diagnostics,
not a claim that every document received a semantic/visual model review.
Only this review's JSON is written. Run again after a corpus/reparse update.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/research/reviews/writing_language.json"
SPEAKER = re.compile(r"^(?:Student(?:\s+\d+)?|Instructor(?:\s*\([^)]*\))?|Professor(?:\s+[^:]+)?|[A-Z][A-Za-z .'-]+\s+Student)\s*:?$", re.I)
TIMESTAMP = re.compile(r"\[\d{1,2}:\d{2}:\d{2}\]")
VISUAL_PDF_REVIEWS = {
    "corpus-01ccb0236758d0": {"rendered_pages": [1], "method": "Poppler 1100px grayscale PNG, inspected in memory",
                            "confirmed_text_fragments": ["permanentl y", "fri ends", "All w\nriters"],
                            "observation": "Visible source has permanently, friends and All writers without internal spaces. Activity/list reading order retained on page 1."},
    "corpus-619a0d9bf3a80d": {"rendered_pages": [1], "method": "Poppler 1100px grayscale PNG, inspected in memory",
                            "confirmed_text_fragments": ["STOR Y", "ide a", "broug ht"],
                            "observation": "Source has STORY, idea and brought without internal spaces. Exercise instruction and its make-it-fiction change request retained."},
    "corpus-91d3dea0a618e4": {"rendered_pages": [1], "method": "Poppler 1100px grayscale PNG, inspected in memory",
                            "confirmed_text_fragments": ["mothe r", "T heir", "o ne"],
                            "observation": "Source words are intact; extracted internal spaces are artifacts. All 10 numbered scenario prompts and optional-choice note retained."},
    "corpus-d3703e71667317": {"rendered_pages": [1], "method": "Poppler 1100px grayscale PNG, inspected in memory",
                            "confirmed_text_fragments": ["as k", "poc kets", "spon taneously"],
                            "observation": "Source words are intact; extracted internal spaces are artifacts. Character sketch instruction, immediate-answer constraint and example questions retained."},
    "corpus-a1ad67791aa46e": {"rendered_pages": [1], "method": "Poppler 1100px grayscale PNG, inspected in memory",
                            "confirmed_text_fragments": [],
                            "observation": "Image-like scanned playwriting syllabus; visibly redacted year/name fields are source content. No attempt to infer redacted fields. No-text/OCR-needed failure is appropriate; remaining pages not visually reviewed."},
}
MANUAL_SAMPLE_IDS = [
    "cmu-learning-principles", "cmu-teaching-principles", "corpus-039b7a527c4249",
    "corpus-dcd6e1a6126a8c", "corpus-508635dfb0b65c",
    "stanford-transcript-html-01", "stanford-transcript-html-02", "stanford-transcript-html-03", "stanford-transcript-pdf-01",
    "yale-psych-lecture-01", "yale-psych-lecture-02", "yale-psych-lecture-03", "yale-psych-lecture-04",
    "yale-psych-lecture-05", "yale-psych-lecture-06", "yale-phil-lecture-01", "yale-phil-lecture-03",
    "corpus-1cd5ed78211aad", "corpus-576d55fe11d889", "corpus-4dea82331a2eeb", "corpus-5351690f46b41e",
    "corpus-d693bb82d7c19d", "corpus-905c7f07b528c5", "corpus-4edae928c9ae11",
    "corpus-98f8ac058e275c", "corpus-2ed9772e7c7a83", "corpus-c5e646aa2b9892", "corpus-1ec299218ff398", "corpus-936a0cee411183",
    "corpus-04891dfbaa4bc5", "corpus-6fa95093cc1a3c", "corpus-2ce5b5f5cb9448", "corpus-ef930f365da127",
    "corpus-51c6872e37167e", "corpus-727c679c95605e", "corpus-1bf0407560ab90", "corpus-8314662d95b8e7",
    "corpus-203604dca837f4", "corpus-4c60520f397caa", "corpus-2ced3f3cdb0c3b", "corpus-03ab1ef7e410ac", "corpus-78bf3773aa3eaa",
    *VISUAL_PDF_REVIEWS,
]


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def norm(value):
    value = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\\([\\`*_{}\[\]()#+.!>~-])", r"\1", value)
    value = value.replace("*", "").replace("_", "")
    return " ".join(value.split())


def tokens(value):
    """Compare word order without confusing inline formatting with new spaces.

    Punctuation/layout fidelity needs the separate quotation/line checks and
    model review; this diagnostic intentionally does not certify it.
    """
    # Merged-cell tables may intentionally be retained as fenced HTML with an
    # explicit warning. Check their visible words without treating tag names as
    # added prose; the report still records this as unrendered table markup.
    value = re.sub(r"```html\s*\n(.*?)\n```",
                   lambda match: visible_text(BeautifulSoup(match[1], "html.parser")), value, flags=re.S)
    return " ".join(re.findall(r"[^\W_]+", norm(value), flags=re.UNICODE))


def visible_text(node):
    """Respect explicit block/br boundaries without inventing inline spaces."""
    parts = []
    boundary = "\ue000"

    def walk(value):
        if isinstance(value, NavigableString):
            parts.append(str(value))
            return
        if not isinstance(value, Tag):
            return
        if value.name == "br":
            parts.append(boundary)
            return
        block = value.name in {"p", "li", "div", "h1", "h2", "h3", "h4", "tr", "td", "th"}
        if block:
            parts.append(boundary)
        for child in value.children:
            walk(child)
        if block:
            parts.append(boundary)

    walk(node)
    return "\n".join(norm(part) for part in "".join(parts).split(boundary) if norm(part))


def speaker(value):
    return re.sub(r"\s+", " ", value).strip(" :\t\n").casefold()


def matches(row):
    value = " ".join(str(row.get(k, "")) for k in ("id", "original_url", "title")).lower()
    url = row.get("original_url", "")
    return (row.get("discipline") == "writing_language" or "transcript" in value or "oyc.yale.edu" in url
            or "cmu" in value and "principle" in value
            or any(x in value for x in ("writing", "literature", "linguistic", "poetry", "fiction", "english", "language", "openlearn")))


def decode_source(raw, url):
    try:
        return raw.decode("utf-8-sig"), "utf-8 (strict decode succeeded)"
    except UnicodeDecodeError:
        if "see.stanford.edu/materials/" in url:
            return raw.decode("cp1252"), "windows-1252 reference (reviewed punctuation in undeclared legacy Stanford HTML)"
        soup = BeautifulSoup(raw, "html.parser")
        return str(soup), "BeautifulSoup source decoding: " + str(soup.original_encoding)


def source_scope(soup, url):
    if "oyc.yale.edu" in url and soup.select_one("#inline_content"):
        return soup.select_one("#inline_content"), "Yale #inline_content transcript", True
    if "see.stanford.edu/materials/" in url and "transcript" in url.lower():
        return soup, "Stanford transcript entire HTML document", True
    if "cmu.edu/teaching/" in url:
        return soup.select_one("#content .content") or soup.select_one("#content") or soup, "CMU #content .content", True
    if "ocw.mit.edu/courses/" in url:
        for selector in ("#course-content-section", "#expanded-description", "#course-description", "#course-main-content"):
            if soup.select_one(selector):
                return soup.select_one(selector), "MIT " + selector, True
    return soup.find("article") or soup.find("main") or soup.body or soup, "generic article/main/body (heuristic)", False


def html_checks(raw, page, url):
    decoded, encoding = decode_source(raw, url)
    soup = BeautifulSoup(decoded, "html.parser")
    scope, selector, exact = source_scope(soup, url)
    md = page.get("markdown", "")
    plain = norm(md)
    words = tokens(md)
    output_lines = md.splitlines()
    output_line_words = [tokens(line) for line in output_lines]
    source_text = norm(scope.get_text(" ", strip=True))
    result = {"scope": selector, "scope_is_specific": exact, "reference_decoding": encoding}
    result["protected_html_table_blocks"] = len(re.findall(r"```html\s*\n\s*<table", md))
    issues = []
    raw_speakers = [speaker(e.get_text(" ", strip=True)) for e in scope.find_all(["b", "strong"])
                    if SPEAKER.fullmatch(e.get_text(" ", strip=True))]
    out_speakers = [speaker(e) for e in re.findall(r"\*{2,3}([^*\n]{1,100})\*{2,3}", md) if SPEAKER.fullmatch(e.strip())]
    result.update(source_speaker_turns=len(raw_speakers), output_speaker_turns=len(out_speakers),
                  source_speaker_counts=dict(Counter(raw_speakers)), output_speaker_counts=dict(Counter(out_speakers)))
    if raw_speakers:
        result["speaker_sequence_equal"] = raw_speakers == out_speakers
        if raw_speakers != out_speakers:
            issues.append({"code": "speaker_turns_changed", "source": len(raw_speakers), "output": len(out_speakers)})
    timestamps = TIMESTAMP.findall(source_text)
    out_times = TIMESTAMP.findall(plain)
    missing_times = list((Counter(timestamps) - Counter(out_times)).elements())
    result.update(source_timestamps=timestamps, output_timestamps=out_times, missing_timestamps=missing_times)
    if missing_times:
        issues.append({"code": "transcript_timestamps_missing", "count": len(missing_times)})
    quotes = []
    quote_lines = [norm(re.sub(r"^\s*>\s?", "", line)) for line in output_lines if re.match(r"^\s*>\s?", line)]
    quoted_md = tokens(" ".join(quote_lines))
    for node in scope.find_all("blockquote"):
        text = norm(visible_text(node))
        if not text:
            continue
        item = {"source_chars": len(text), "lead": text[:100], "text_retained": tokens(text) in words,
                "quote_boundary_retained": tokens(text) in quoted_md, "source_br_count": len(node.find_all("br"))}
        if item["source_br_count"]:
            # Only explicit HTML line breaks are judged, never guessed wrapping.
            segments = visible_text(node).splitlines()
            line_indices = []
            cursor = 0
            for segment in segments:
                segment_words = tokens(segment)
                found = [i for i, line in enumerate(output_line_words) if i >= cursor and segment_words in line]
                line_indices.append(found[0] if found else None)
                if found:
                    cursor = found[0] + 1
            item["explicit_line_segments"] = len(segments)
            item["distinct_output_lines"] = len(set(i for i in line_indices if i is not None))
            item["explicit_line_breaks_retained"] = (all(i is not None for i in line_indices)
                                                      and len(set(line_indices)) == len(segments))
            if not item["explicit_line_breaks_retained"]:
                issues.append({"code": "quotation_explicit_line_breaks_lost", "lead": text[:90],
                               "source_segments": len(segments), "output_lines": item["distinct_output_lines"]})
        if not item["text_retained"]:
            issues.append({"code": "quotation_text_changed_or_missing", "lead": text[:90]})
        elif not item["quote_boundary_retained"]:
            issues.append({"code": "quotation_boundary_lost", "lead": text[:90]})
        quotes.append(item)
    result["blockquotes"] = quotes
    source_quote_counts = Counter(tokens(visible_text(node)) for node in scope.find_all("blockquote")
                                  if node.get_text(" ", strip=True))
    repeated_quotes = []
    for text, count in source_quote_counts.items():
        if count > 1:
            actual = quoted_md.count(text)
            text_actual = words.count(text)
            repeated_quotes.append({"lead": text[:100], "source_occurrences": count,
                                    "output_quoted_occurrences": actual, "output_text_occurrences": text_actual})
            if text_actual < count:
                issues.append({"code": "repeated_quotation_removed", "source_occurrences": count,
                               "output_occurrences": text_actual, "lead": text[:90]})
    result["repeated_quotations"] = repeated_quotes
    paragraphs = []
    for node in scope.find_all(["p", "li"]):
        if node.find(["p", "li"]):
            continue
        text = norm(visible_text(node))
        if len(text.split()) >= 12:
            paragraphs.append(text)
    paragraphs = list(dict.fromkeys(paragraphs))
    # Every qualified paragraph is checked; no sampling within a matching row.
    missing_paragraphs = [t for t in paragraphs if tokens(t) not in words]
    result.update(paragraphs_checked=len(paragraphs), paragraphs_word_sequence_missing=len(missing_paragraphs),
                  paragraph_missing_examples=[t[:180] for t in missing_paragraphs[:8]])
    if missing_paragraphs:
        issues.append({"code": "paragraph_text_difference", "missing": len(missing_paragraphs), "total": len(paragraphs),
                       "scope_is_specific": exact})
    bibliographies = []
    for heading in scope.find_all(["h1", "h2", "h3", "h4"]):
        if re.fullmatch(r"(?:bibliography|references|works cited)", heading.get_text(" ", strip=True), re.I):
            following = heading.find_next_sibling()
            while following and following.name not in ("h1", "h2", "h3", "h4"):
                for item in following.find_all("li"):
                    text = norm(visible_text(item))
                    bibliographies.append({"lead": text[:100], "retained": tokens(text) in words})
                following = following.find_next_sibling()
    result["bibliography_entries"] = bibliographies
    if any(not entry["retained"] for entry in bibliographies):
        issues.append({"code": "bibliography_entry_changed_or_missing", "count": sum(not e["retained"] for e in bibliographies)})
    inline_refs = []
    for anchor in scope.find_all("a", href=True):
        href = anchor["href"]
        if re.search(r"(?:#(?:fn|note|footnote|ref)[-_\d]|#\d|#sdfootnote)", href, re.I):
            target = urljoin(url, href)
            inline_refs.append({"label": anchor.get_text(" ", strip=True)[:80], "target": target,
                                "inline_link_retained": target in md.replace("\\_", "_") or href in md})
    result["footnote_reference_links"] = inline_refs
    if any(not r["inline_link_retained"] for r in inline_refs):
        issues.append({"code": "footnote_inline_link_missing", "count": sum(not r["inline_link_retained"] for r in inline_refs)})
    explicit_author = [m.get("content") for m in soup.find_all("meta")
                       if (m.get("name") or m.get("property") or "").lower() in ("author", "citation_author", "dc.creator") and m.get("content")]
    result["explicit_author_metadata"] = explicit_author
    result["extracted_authors"] = page.get("authors", [])
    if explicit_author and any(author not in page.get("authors", []) for author in explicit_author):
        issues.append({"code": "explicit_author_metadata_missing"})
    pub_markers = bool(re.search(r"article:published_time|datePublished|citation_publication_date|dcterms.date|dc.date", decoded, re.I))
    result.update(published_at=page.get("published_at"), explicit_publication_marker_seen=pub_markers,
                  date_provenance=page.get("date_provenance"))
    if page.get("published_at") and not pub_markers:
        issues.append({"code": "publication_date_without_explicit_marker", "value": page["published_at"]})
    output_links = set(page.get("links", [])) | {r.get("url") for r in page.get("resources", []) if isinstance(r, dict)}
    license_links = []
    for anchor in soup.find_all("a", href=True):
        if "creativecommons.org/licenses/" in anchor["href"]:
            target = urljoin(url, anchor["href"])
            license_links.append({"source_url": target, "label": anchor.get_text(" ", strip=True),
                                  "link_retained": target in output_links or target in md})
    result["creative_commons_links"] = license_links
    unicode_counts = {}
    for name, pattern in (("hangul", r"[\uac00-\ud7a3]"), ("ipa", r"[\u0250-\u02af]"),
                          ("greek", r"[\u0370-\u03ff]"), ("replacement", "\ufffd")):
        unicode_counts[name] = {"source_scope": len(re.findall(pattern, source_text)), "output": len(re.findall(pattern, md))}
    result["unicode_counts"] = unicode_counts
    if unicode_counts["replacement"]["output"]:
        issues.append({"code": "replacement_character_in_output", "count": unicode_counts["replacement"]["output"]})
    if "Stanford transcript" in selector:
        odd = {char: md.count(char) for char in ("Ā", "Ś", "Ō", "Ņ", "Ļ", "ņ") if md.count(char) and char not in source_text}
        if odd:
            issues.append({"code": "legacy_punctuation_misdecoded", "introduced_characters": odd})
    return result, issues


def main():
    manifest_path = ROOT / "docs/research/crawl-samples.json"
    manifest = read_json(manifest_path)
    rows = [r for r in manifest.get("samples", []) if matches(r)]
    results = []
    for row in rows:
        item = {"id": row["id"], "url": row.get("original_url"), "collection_status": row.get("status"),
                "collection_discipline": row.get("discipline"), "learner_alignment": row.get("learner_alignment"), "versions": {}}
        if row.get("status") != "success":
            item["collection_error"] = row.get("error")
        raw_path = ROOT / row["raw_path"] if row.get("raw_path") else None
        if raw_path and raw_path.exists():
            raw = raw_path.read_bytes()
            item.update(raw_path=raw_path.relative_to(ROOT).as_posix(), raw_sha256=hashlib.sha256(raw).hexdigest(),
                        raw_hash_matches_manifest=hashlib.sha256(raw).hexdigest() == row.get("raw_sha256"))
            pdf_reader = None
            if raw_path.suffix.lower() == ".pdf":
                pdf_reader = PdfReader(raw_path, strict=False)
                item["source_pdf_pages"] = len(pdf_reader.pages)
            if row["id"] in VISUAL_PDF_REVIEWS:
                item["model_visual_review"] = VISUAL_PDF_REVIEWS[row["id"]]
            for version, folder in (("baseline", "data/quality-samples"), ("reparsed", "data/quality-reparsed")):
                output = ROOT / folder / (row["id"] + ".json")
                if not output.exists():
                    continue
                page = read_json(output)
                result = {"output_path": output.relative_to(ROOT).as_posix(), "engine": page.get("engine"),
                          "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                          "extraction_revision_sha256": page.get("extraction_revision_sha256"),
                          "characters": len(page.get("markdown", "")), "warnings": page.get("warnings", []),
                          "diagnostics": []}
                if raw_path.suffix.lower() == ".html":
                    result["html"], result["diagnostics"] = html_checks(raw, page, item["url"])
                else:
                    result["non_html_scope"] = "Raw hash, saved text presence, page-count/markers and replacement-character checks; rendering only for explicitly named manual-review pages."
                    if pdf_reader:
                        markers = [int(v) for v in re.findall(r"^## Page (\d+)\s*$", page.get("markdown", ""), flags=re.M)]
                        result["pdf_page_markers"] = markers
                        if markers != list(range(1, len(pdf_reader.pages) + 1)):
                            result["diagnostics"].append({"code": "pdf_page_marker_mismatch", "source_pages": len(pdf_reader.pages), "markers": markers})
                    count = page.get("markdown", "").count("\ufffd")
                    if count:
                        result["diagnostics"].append({"code": "replacement_character_in_output", "count": count})
                    visual = VISUAL_PDF_REVIEWS.get(row["id"], {})
                    fragments = [v for v in visual.get("confirmed_text_fragments", []) if v in page.get("markdown", "")]
                    if fragments:
                        result["diagnostics"].append({"code": "visually_confirmed_pdf_word_splits", "examples": fragments})
                item["versions"][version] = result
        results.append(item)
    summary = {}
    for version in ("baseline", "reparsed"):
        evaluated = [r["versions"][version] for r in results if version in r["versions"]]
        html_rows = [row["html"] for row in evaluated if "html" in row]
        summary[version] = {"outputs_checked": len(evaluated),
                            "rows_with_diagnostics": sum(bool(r["diagnostics"]) for r in evaluated),
                            "extraction_revision_sha256_values": sorted({r["extraction_revision_sha256"] for r in evaluated if r.get("extraction_revision_sha256")}),
                            "diagnostic_counts": dict(Counter(d["code"] for r in evaluated for d in r["diagnostics"])),
                            "html_checks": {"rows": len(html_rows), "paragraph_word_sequences": sum(row["paragraphs_checked"] for row in html_rows),
                                            "source_speaker_turns": sum(row["source_speaker_turns"] for row in html_rows),
                                            "source_timestamps": sum(len(row["source_timestamps"]) for row in html_rows),
                                            "blockquotes": sum(len(row["blockquotes"]) for row in html_rows),
                                            "quotations_with_explicit_br": sum(bool(q["source_br_count"]) for row in html_rows for q in row["blockquotes"])}}
    report = {"schema_version": 1, "discipline": "writing_language_literature",
              "generated_at": datetime.now(timezone.utc).isoformat(),
              "scope": "All rows matching transcripts/Yale/CMU-principles/writing/literature/language terms in the captured manifest; no network.",
              "method": "Deterministic source comparison for each matching row, followed by model template/anomaly review documented in writing_language.md.",
              "caveat": "Diagnostics are not verdicts. Markdown formatting, source errors and heuristic source boundaries can produce differences. Non-HTML is not rendered or semantically certified.",
              "manifest_rows": len(manifest.get("samples", [])), "matching_rows": len(results),
              "collection_status_counts": dict(Counter(r["collection_status"] for r in results)),
              "writing_language_bucket_status_counts": dict(Counter(r["collection_status"] for r in results if r.get("collection_discipline") == "writing_language")),
              "coverage": {"deterministic_row_count": len(results), "manual_sample_ids": MANUAL_SAMPLE_IDS,
                           "pdf_visual_spots": [{"id": ident, "physical_pages": review["rendered_pages"]} for ident, review in VISUAL_PDF_REVIEWS.items()],
                           "all_pdf_pages_visually_reviewed": False},
              "summary": summary, "rows": results}
    if OUT.exists():
        prior_review = read_json(OUT).get("model_review")
        if prior_review:
            report["model_review"] = prior_review
            report["model_review"]["applies_to_saved_replay"] = (
                summary["reparsed"]["extraction_revision_sha256_values"]
                == [prior_review.get("replay_revision_sha256")])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("manifest_rows", "matching_rows", "collection_status_counts", "summary")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
