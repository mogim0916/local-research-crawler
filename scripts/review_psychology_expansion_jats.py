"""Offline source-fidelity diagnostics for the frozen psychology JATS smoke.

Reviewer-authored observations are explicit below. This does not certify
scientific truth or mutate the original source/output artifacts.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from lxml import etree
from lxml import html as lhtml
from markdown_it import MarkdownIt

from local_crawler.pmc_fulltext import extract_pmc_efetch

BASE = Path("docs/research/expansion/reviews")
RAW = Path("data/provider-smoke/pmc11260570-efetch.raw.xml")
SAVED = Path("data/provider-smoke/pmc11260570-efetch.page.json")
MANIFEST = Path("docs/research/expansion/pmc-efetch-smoke.json")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def norm(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()


def words(value):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFC", value).casefold()))


def diagnose(article, page):
    body = article.find("body")
    rendered = lhtml.fromstring(MarkdownIt("commonmark", {"html": True}).render(page["markdown"]))
    visible = words(" ".join(rendered.itertext()))
    paragraphs, quotes, headings, references, prose_segments = [], [], [], [], []
    for paragraph in body.findall(".//p"):
        clone = copy.deepcopy(paragraph)
        for quote in clone.findall(".//disp-quote"):
            quote.getparent().remove(quote)
        value = norm("".join(clone.itertext()))
        if value:
            prose_segments.append(value)
            paragraphs.append({
                "id": paragraph.get("id") or paragraph.getparent().get("id"),
                "type": "participant_quote" if paragraph.getparent().tag == "disp-quote" else "narrative",
                "normalized_word_sequence_present": words(value) in visible,
            })
    for quote in body.findall(".//disp-quote"):
        value = words("".join(quote.itertext()))
        quotes.append({
            "id": quote.get("id"), "text_present": value in visible,
            "inside_rendered_blockquote": any(
                value in words("".join(node.itertext())) for node in rendered.findall(".//blockquote")
            ),
        })
    for section in body.findall(".//sec"):
        title = norm("".join(section.find("title").itertext()))
        level = 3 + sum(node.tag == "sec" for node in section.iterancestors())
        headings.append({
            "id": section.get("id"), "title": title, "level": level,
            "matching_heading": any(
                norm("".join(node.itertext())) == title for node in rendered.findall(f".//h{level}")
            ),
        })
    output_refs = {entry["id"]: entry for entry in page["references"]}
    for reference in article.findall("./back/ref-list/ref"):
        output = output_refs.get(reference.get("id"))
        identifiers = {
            node.get("pub-id-type"): "".join(node.itertext())
            for node in reference.findall(".//pub-id")
        }
        title = reference.find(".//article-title")
        references.append({
            "id": reference.get("id"), "record_present": bool(output),
            "title_preserved": title is None or words("".join(title.itertext())) in words(output["text"]),
            "doi_preserved": not identifiers.get("doi") or identifiers["doi"] == output.get("doi"),
            "pmid_preserved": not identifiers.get("pmid") or identifiers["pmid"] == output.get("pmid"),
        })
    hrefs = {node.get("href") for node in rendered.findall(".//a")}
    anchors = {node.get("id") for node in rendered.iter() if node.get("id")}
    crossrefs = [{
        "target": node.get("rid"),
        "link_and_target_present": "#" + node.get("rid") in hrefs and node.get("rid") in anchors,
    } for node in body.findall(".//xref")]
    return {
        "paragraph_checks": paragraphs, "quote_checks": quotes, "heading_checks": headings,
        "reference_checks": references, "body_crossreference_checks": crossrefs,
        "summary": {
            "paragraph_nodes": len(paragraphs),
            "paragraph_word_sequences_present": sum(x["normalized_word_sequence_present"] for x in paragraphs),
            "source_quotes": len(quotes), "quote_texts_present": sum(x["text_present"] for x in quotes),
            "quote_boundaries_preserved": sum(x["inside_rendered_blockquote"] for x in quotes),
            "source_body_headings": len(headings),
            "heading_levels_present": sum(x["matching_heading"] for x in headings),
            "references": len(references),
            "reference_identity_title_checks_passed": sum(
                all(value for key, value in entry.items() if key != "id") for entry in references
            ),
            "body_reference_calls": len(crossrefs),
            "body_reference_calls_resolved": sum(x["link_and_target_present"] for x in crossrefs),
            "rendered_blockquote_count": len(rendered.findall(".//blockquote")),
            "replacement_characters": page["markdown"].count("\ufffd"),
            "c0_controls_excluding_whitespace": sum(
                ord(char) < 32 and char not in "\n\r\t" for char in page["markdown"]
            ),
        },
        "method": "CommonMark HTML rendering; NFC casefolded Unicode word-sequence presence for each source narrative and quote separately. Punctuation/whitespace normalization is not a fidelity proof; quote structure and numerical/qualification wording were reviewed separately.",
        "independent_fixture_prose_metric": {
            "method": "For this fixture, remove nested disp-quote from each outer p, then enumerate narrative and quote paragraphs in document order once; join normalized segments with two linefeeds. No source tables/figures/footnotes require exclusion here.",
            "segments": len(prose_segments),
            "expected_characters": len("\n\n".join(prose_segments)),
            "expected_sha256": hashlib.sha256("\n\n".join(prose_segments).encode()).hexdigest(),
            "reported_characters": page["body_text_chars"],
            "reported_prose_sha256": page["body_prose_hash"],
            "characters_match": page["body_text_chars"] == len("\n\n".join(prose_segments)),
            "hash_matches": page["body_prose_hash"] == hashlib.sha256("\n\n".join(prose_segments).encode()).hexdigest(),
        },
    }


def main():
    raw = RAW.read_bytes()
    original = json.loads(SAVED.read_text(encoding="utf-8"))
    article = etree.fromstring(raw).find("article")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    entry = next(row for row in manifest["results"] if row["pmcid"] == "PMC11260570")
    assert sha(RAW) == entry["raw_sha256"] and sha(SAVED) == entry["page_sha256"]
    modules = {str(path): sha(path) for path in [Path("src/local_crawler/jats.py"), Path("src/local_crawler/pmc_fulltext.py")]}
    fresh = extract_pmc_efetch(raw, original["api_source_url"])
    assert all(sha(Path(path)) == value for path, value in modules.items())
    old, new = diagnose(article, original), diagnose(article, fresh)
    assert old["summary"]["quote_boundaries_preserved"] == 6
    assert new["summary"]["quote_boundaries_preserved"] == 18
    assert new["independent_fixture_prose_metric"]["hash_matches"]
    for key, count in [("paragraph_word_sequences_present", 53), ("heading_levels_present", 24),
                       ("reference_identity_title_checks_passed", 39), ("body_reference_calls_resolved", 48)]:
        assert new["summary"][key] == count
    report = {
        "schema_version": "psychology-expansion-jats-review-1.0",
        "status": "actual_source_review_with_fixed_direct_replay_pending_authoritative_saved_replay",
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "reviewer": "source_quality / psychology", "requested_model": "GPT-6 Astra Max",
        "scope": "One official PMC EFetch JATS qualitative health-communication article; not all JATS templates or all psychology works.",
        "capture_manifest": MANIFEST.as_posix(), "capture_manifest_sha256": sha(MANIFEST),
        "raw_path": RAW.as_posix(), "raw_sha256": sha(RAW),
        "saved_output_path": SAVED.as_posix(), "saved_output_sha256": sha(SAVED),
        "captured_jats_module_sha256": manifest["jats_sha256"],
        "raw_and_saved_hashes_match_manifest": True, "network_refetches": 0, "source_files_changed": False,
        "identity": {
            "title": original["title"], "doi": original["identifiers"]["doi"],
            "pmid": original["identifiers"]["pmid"], "pmcid": original["identifiers"]["pmcid"],
            "authors": original["authors"], "journal": original["journal"], "publisher": original["publisher"],
            "epub": "2024-06-25", "collection_date": "2024-12-15",
            "source": "Primary article/front article-meta and journal-meta checked; references not used as article identity.",
            "license_url": "https://creativecommons.org/licenses/by-nc/4.0/",
            "bibliographic_fields_match_primary_source": True,
        },
        "eligibility": {
            "substantive_primary_body": True, "abstract_only": False,
            "structurally_eligible_main_text_documents_in_this_review": 1,
            "global_unique_work_count_verified": False,
            "discipline_assignment": "Psychology/decision communication cross-review; primary allocation must remain unique and follow collection provenance.",
            "ready_for_quote_sensitive_research_on_saved_output": False,
            "ready_for_quote_sensitive_research_on_direct_replay": True,
            "scientific_claim_truth_verified": False,
        },
        "baseline_diagnostics": old,
        "manual_source_output_checks": [
            {"locator": "body/s0010/p0055", "check": "Purposeful English-speaking Ontario caregivers and professionals, not a representative sample of all older adults.", "result": "preserved"},
            {"locator": "body/s0035/p0080", "check": "16 people aged 30-79; four one-on-one interviews, four paired interviews and one four-person focus group; 63% female; focus group 62 minutes; interviews 21-108 minutes, mean 59.", "result": "preserved"},
            {"locator": "body/s0015/p0050 and s0095", "check": "Supporting role, early evaluation and conflicting preferences about open community access retained; no extraction-induced proven-efficacy claim.", "result": "preserved"},
            {"locator": "dq0005..dq0090", "check": "All 18 quotations and participant-role attributions present; twelve saved quote boundaries fail CommonMark.", "result": "words_preserved_structure_defect"},
            {"locator": "body/s0095/p0165 and s0100/p0170", "check": "One-province sampling limit and need for further benefits, harms and implementation research retained.", "result": "preserved"},
            {"locator": "body/s0110, s0115 and COI-statement", "check": "Grant, author roles and competing-interest declaration retained; funder DOI concatenated to name.", "result": "preserved_with_low_formatting_issue"},
        ],
        "findings": [
            {"id": "PSY-JATS-001", "severity": "medium", "kind": "participant_quote_boundary",
             "affected_quote_ids": [x["id"] for x in old["quote_checks"] if not x["inside_rendered_blockquote"]],
             "observed": "Twelve of eighteen source quotes begin as an inline > immediately after narrative; six render as blockquotes.",
             "impact": "Clear typographic distinction between author narrative and participant voice is lost despite complete words and labels.",
             "status": "fixed_and_independently_verified_in_direct_replay; saved capture remains baseline"},
            {"id": "PSY-JATS-002", "severity": "low", "kind": "funding_identifier_presentation",
             "locator": "body/s0110/p0180/institution-wrap",
             "observed": "Funder DOI and institution name concatenate in prose.", "status": "known_minor_limit"},
            {"id": "PSY-JATS-003", "severity": "low", "kind": "section_label_presentation",
             "observed": "Section names, levels and IDs retained; source numerical section labels not rendered.",
             "impact": "Section-number citation is less convenient; prose and hierarchy remain.", "status": "known_minor_limit"},
            {"id": "PSY-JATS-004", "severity": "low", "kind": "body_prose_metric_double_count",
             "observed": "Saved body_text_chars is 30,930 because nested quote text contributes through both the enclosing p and quote p. Independent once-only source traversal gives 25,736.",
             "impact": "Body-length and prose-hash diagnostics were misleading; no extra source words occur in the Markdown and eligibility does not change for this substantial article.",
             "status": "fixed_and_independently_verified_in_direct_replay; Markdown unchanged by metric-only fix"},
        ],
        "direct_replay_review": {
            "authoritative_saved_replay": False, "module_sha256": modules, "raw_sha256": sha(RAW),
            "output_markdown_sha256": hashlib.sha256(fresh["markdown"].encode()).hexdigest(),
            "output_character_count": len(fresh["markdown"]), "diagnostics": new,
            "changed": "Block boundaries separate all eighteen participant quotations from enclosing narrative.",
            "identity_unchanged": all(fresh[key] == original[key] for key in ["title", "authors", "identifiers", "publication_dates"]),
            "frozen_saved_output_untouched": sha(SAVED) == entry["page_sha256"],
        },
        "coverage": {
            "raw_documents_checked": 1, "saved_output_documents_checked": 1, "direct_replays_checked": 1,
            "manual_main_body_read_documents": 1, "manual_full_bibliography_semantics_checked": 0,
            "deterministic_body_paragraph_nodes": 53, "participant_quote_structures": 18,
            "references_identity_title_checked": 39, "pdf_pages_visually_reviewed": 0,
            "figure_pixels_viewed": 0, "source_tables": 0, "source_figures": 0,
            "source_math_nodes": 0, "source_footnotes": 0, "all_expansion_documents_semantically_verified": False,
        },
        "limits": [
            "Source fidelity review does not validate mortality prediction or provide medical advice.",
            "No tables, figures, formulas or footnotes occur here; this sample cannot validate those JATS paths.",
            "No PDF rendition or linked external references fetched or visually compared.",
            "Normalized word sequences alone cannot establish punctuation, typography or scientific correctness.",
            "Official acquisition and explicit metadata do not establish scientific truth; research-article is source-declared.",
        ],
    }
    target = BASE / "psychology-jats-review.json"
    if target.exists():
        previous = json.loads(target.read_text(encoding="utf-8"))
        history = previous.get("prior_direct_replay_revisions", [])
        prior = previous.get("direct_replay_review", {})
        if prior.get("module_sha256") != modules:
            history.append({
                "reviewed_at": previous.get("reviewed_at"),
                "module_sha256": prior.get("module_sha256"),
                "output_markdown_sha256": prior.get("output_markdown_sha256"),
                "diagnostic_summary": prior.get("diagnostics", {}).get("summary"),
            })
        report["prior_direct_replay_revisions"] = history
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"path": str(target), "sha256": sha(target), "baseline": old["summary"], "direct_replay": new["summary"]}))


if __name__ == "__main__":
    main()
