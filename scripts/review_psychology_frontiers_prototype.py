"""Bounded saved-source review; does not re-extract or modify production data."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from lxml import html
from markdown_it import MarkdownIt


ROOT = Path(__file__).resolve().parents[1]
CID = "exp-545ae29463f9d9aa2667"
BASE = Path("docs/research/expansion/optimization/scholarly-html-fixes")
OUT = Path("docs/research/expansion/reviews/incremental/20261130T145717Z")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def main() -> None:
    evidence_path = BASE / "verification.json"
    evidence_bytes = (ROOT / evidence_path).read_bytes()
    evidence = json.loads(evidence_bytes)
    case = next(row for row in evidence["cases"] if row["id"] == CID)
    raw_path = Path(case["raw_path"])
    raw = (ROOT / raw_path).read_bytes()
    assert digest(raw) == case["raw_sha256"]
    page_path = BASE / "outputs" / f"{CID}.json"
    page_bytes = (ROOT / page_path).read_bytes()
    wrapper = json.loads(page_bytes)
    page = wrapper["page"]
    markdown = page["markdown"]
    md_path = BASE / "outputs" / f"{CID}.md"
    assert (ROOT / md_path).read_bytes() == markdown.encode("utf-8")
    assert digest(markdown.encode("utf-8")) == case["markdown_sha256"]

    tree = html.fromstring(raw)
    scope = tree.xpath(
        '//div[contains(concat(" ",normalize-space(@class)," ")," ArticleContent ")]'
    )
    assert len(scope) == 1
    source = html.fromstring(html.tostring(scope[0]))
    summaries = source.xpath('./div[contains(@class,"Summary")]')
    assert len(summaries) == 1
    source.remove(summaries[0])
    rendered = html.fromstring(
        "<div>" + MarkdownIt("commonmark").render(markdown) + "</div>"
    )
    source_p = [norm(node.text_content()) for node in source.xpath(".//p")]
    output_p = [norm(node.text_content()) for node in rendered.xpath(".//p")]
    assert source_p == output_p
    source_h = [(n.tag, norm(n.text_content())) for n in source.xpath(".//h2|.//h3")]
    output_h = [(n.tag, norm(n.text_content())) for n in rendered.xpath(".//h2|.//h3")]
    assert source_h == output_h
    source_links = [(norm(n.text_content()), n.get("href")) for n in source.xpath(".//a[@href]")]
    output_links = [(norm(n.text_content()), n.get("href")) for n in rendered.xpath(".//a[@href]")]
    assert source_links == output_links

    def meta(name: str) -> list[str]:
        return [norm(x) for x in tree.xpath(f'//meta[@name="{name}"]/@content')]

    assert meta("citation_title") == [page["title"]]
    assert meta("citation_author") == page["authors"]
    assert meta("citation_publication_date")[0].replace("/", "-") == page["published_at"]
    assert meta("citation_doi") == [case["source_doi_assertion"]]
    assert meta("citation_article_type") == ["Editorial"]
    assert page["quality"]["source_reviewed"] is False
    assert not source.xpath(".//table|.//figure|.//img")
    assert not page["images"]

    report = {
        "schema_version": "bounded-prototype-source-review-1",
        "status": "pass_bounded_saved_prototype_not_canonical",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reviewer_role": "existing_psychology_and_global_quality_reviewer",
        "capture_id": CID,
        "inputs": {
            "engineer_evidence_path": evidence_path.as_posix(),
            "engineer_evidence_sha256": digest(evidence_bytes),
            "raw_path": raw_path.as_posix(),
            "raw_sha256": digest(raw),
            "prototype_page_path": page_path.as_posix(),
            "prototype_page_sha256": digest(page_bytes),
            "prototype_markdown_path": md_path.as_posix(),
            "literal_markdown_sha256": digest(markdown.encode("utf-8")),
            "prototype_code_hashes": evidence["modules"],
            "prototype_patch_sha256": evidence["patch_sha256"],
        },
        "source_scope": {
            "selector": "div.ArticleContent excluding direct div.Summary",
            "observed_genre": "authored_research_topic_editorial",
            "main_body_present_in_raw": True,
            "source_title": page["title"],
            "source_doi": case["source_doi_assertion"],
            "not_an_empirical_original_study": True,
            "summary_exclusion": "Keywords, citation/copyright/contact and duplicate disclaimer metadata; not a missing argumentative section.",
        },
        "checks": {
            "raw_and_saved_prototype_hashes_match": True,
            "ordered_full_paragraphs_exact_after_whitespace_normalization": len(source_p),
            "ordered_heading_text_and_levels_exact": len(source_h),
            "ordered_link_label_and_target_pairs_exact": len(source_links),
            "doi_citation_links": sum("doi.org/" in (url or "") for _, url in source_links),
            "metadata_title_author_publication_date_matches_explicit_source": True,
            "online_date_not_substituted_for_publication_date": True,
            "article_content_figure_table_counts": {"figures": 0, "tables": 0},
            "excluded_summary_crossmark_icon_not_promoted_to_figure": True,
            "runtime_source_reviewed_flag_remains_false": True,
        },
        "manual_source_output_observations": [
            "Read the saved Introduction, sensory/multisensory, cognitive-affective, clinical/methodological and Conclusion sections and their corresponding prototype Markdown. All authored discussion and nine inline study DOI links are retained in source order.",
            "Read the four statement sections. Author contributions, conflict declaration, generative-AI statement including figure-alt disclosure, and publisher note are preserved.",
            "Raw visible article body differs in places from citation_abstract metadata; checks use the visible authored body, not abstract metadata as a surrogate.",
        ],
        "coverage": {
            "saved_sources_reviewed": 1,
            "saved_prototype_outputs_reviewed": 1,
            "canonical_outputs_reviewed": 0,
            "database_or_fts_checks": 0,
            "network_requests": 0,
            "image_pixels_or_pdf_pages_reviewed": 0,
        },
        "disposition": "Old 87-character captured output remains historical and ineligible. The prototype repairs this exact authored-body omission; a future saved canonical output and staging delivery must be checked before any hold-release/admission claim.",
        "limits": [
            "No bibliography, scientific figure, table or equation is present in this authored scope; those fidelity dimensions are untested here.",
            "This checks extraction and source provenance, not the correctness of neuroscientific claims or peer-review quality.",
            "Generic extraction output does not itself project a precise editorial genre or scholarly DOI field; source observations are recorded here without inventing runtime metadata.",
        ],
    }
    output = ROOT / OUT / "psychology-frontiers-prototype-review.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"path": output.relative_to(ROOT).as_posix(), "sha256": digest(output.read_bytes()), "checks": report["checks"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
