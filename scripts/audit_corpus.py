"""Read-only diagnostics for captured crawler outputs and their source bytes.

This does not fetch, reparse with the production extractor, or certify meaning.
All diagnostics are signals for source comparison, not model review results.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import copy
from datetime import datetime, timezone
import hashlib
from html import unescape as unescape_entities
import json
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from lxml import html
from pypdf import PdfReader
from trafilatura.utils import decode_file

ROOT = Path(__file__).resolve().parents[1]
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
RESOURCE_SUFFIXES = {".pdf", ".docx", ".zip", ".txt", ".py", ".ipynb", ".m", ".r", ".srt", ".vtt", ".mp4", ".webm"}


def independent_html_decode(raw: bytes) -> tuple[str, str]:
    """Honor declared HTML charset, then UTF-8; retain uncertain legacy warning.

    Do not reuse the extractor's probabilistic detector: both sides choosing the
    same wrong codepage would give misleading exact text-coverage results.
    """
    declared = re.search(br"charset\s*=\s*['\"]?([A-Za-z0-9_-]+)", raw[:8192], re.I)
    if declared:
        encoding = declared[1].decode("ascii")
        try:
            return raw.decode(encoding), "declared:" + encoding
        except (UnicodeError, LookupError):
            pass
    try:
        return raw.decode("utf-8-sig"), "valid_utf8"
    except UnicodeDecodeError:
        return raw.decode("windows-1252", errors="replace"), "unlabelled_legacy_windows1252_review_required"


def normalized_text(value: str) -> str:
    # Faithful output may deliberately retain sup/sub or a merged HTML table.
    # Do not count markup/attributes as prose between the source's words.
    value = unescape_entities(value)
    value = re.sub(r"\[([^\]]*)\]\((?:https?://|#)[^)]*\)", r"\1", value)
    value = re.sub(r"</?(?:sup|sub|u|a|b|strong|em|i|span)\b[^>]*>", "", value, flags=re.I)
    value = re.sub(r"</?(?:table|tbody|thead|tfoot|tr|td|th|caption|p|div|br|ul|ol|li|section|figure|figcaption|img)\b[^>]*>", " ", value, flags=re.I)
    return " ".join(WORDS.findall(value.casefold()))


def normalized_url(value: str, base: str = "") -> str:
    parsed = urlsplit(urljoin(base, value.replace("&amp;", "&")))
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), unquote(parsed.path), parsed.query, ""))


def first(nodes):
    return nodes[0] if nodes else None


def source_scope(tree, url: str):
    """Independent, observable source regions; never imports extractor internals."""
    host = urlsplit(url).hostname or ""
    if host == "ocw.mit.edu":
        for element_id in ("course-content-section", "expanded-description", "course-description", "course-main-content"):
            node = first(tree.xpath(f'//*[@id="{element_id}"]'))
            if node is not None:
                return copy.deepcopy(node), f"mit:#{element_id}", True
    if host == "see.stanford.edu" and "/course/" in urlsplit(url).path.lower():
        node = html.Element("section")
        for item in tree.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," video-player ")]'):
            node.append(copy.deepcopy(item))
        for element_id in ("course-details", "course-sessions"):
            for item in tree.xpath(f'//*[@id="{element_id}"]'):
                node.append(copy.deepcopy(item))
        if len(node):
            return node, "see:video-player+course-details+course-sessions", True
    if host == "arxiv.org" and "/abs/" in urlsplit(url).path:
        node = first(tree.xpath('//blockquote[contains(@class,"abstract")]'))
        if node is not None:
            return copy.deepcopy(node), "arxiv:blockquote.abstract", True
    if host == "oyc.yale.edu":
        node = first(tree.xpath("//main"))
        if node is not None:
            # Transcript, assigned readings and downloads are siblings of the
            # overview article. An article-only audit would miss that loss.
            return copy.deepcopy(node), "yale:main-with-transcript-and-sidebar", True
    # Generic scopes are explicitly marked heuristic, not complete source truth.
    for xpath, label in (("//main", "generic:main"), ("//article", "generic:article"), ("//body", "generic:body")):
        nodes = tree.xpath(xpath)
        node = max(nodes, key=lambda item: len(item.text_content().strip())) if nodes else None
        if node is not None:
            return copy.deepcopy(node), label, False
    return copy.deepcopy(tree), "generic:document", False


def resource_kind(href: str, label: str) -> str | None:
    path = urlsplit(href).path.lower()
    suffix = Path(path).suffix
    value = (path + " " + label).lower()
    if "transcript" in value:
        return "transcript"
    if suffix in RESOURCE_SUFFIXES:
        return suffix.removeprefix(".")
    if re.match(r"session\s+\d+\s*:", label, re.I):
        return "numbered_session"
    if "/resources/" in path:
        return "resource_page"
    return None


def add_issue(result: dict, code: str, detail, *, severity: str = "review") -> None:
    result["diagnostics"].append({"code": code, "severity": severity, "detail": detail})


def html_diagnostics(raw: bytes, page: dict, url: str, result: dict) -> None:
    parser = html.HTMLParser(no_network=True, recover=True, remove_comments=True, huge_tree=False)
    decoded, decoding_basis = independent_html_decode(raw)
    tree = html.document_fromstring(decoded, parser=parser)
    scope, selector, specific = source_scope(tree, url)
    markdown = page.get("markdown", "")
    text = normalized_text(markdown)
    md_urls = unquote(markdown.replace("\\_", "_").replace("&amp;", "&"))
    public_urls = {
        normalized_url(item["url"], url)
        for item in page.get("resources", []) if isinstance(item, dict) and item.get("url")
    }
    expected = {}
    for anchor in scope.xpath('.//a[@href]'):
        href = anchor.get("href", "")
        if href.startswith("#") or urlsplit(urljoin(url, href)).scheme not in {"http", "https"}:
            continue
        label = " ".join(anchor.text_content().split())
        resolved = normalized_url(href, url)
        kind = resource_kind(resolved, label)
        if kind:
            expected.setdefault(resolved, {"kind": kind, "label": label[:160]})
    missing = []
    retained_counts = Counter()
    for href, info in expected.items():
        # URL presence is separately counted from downloading linked content.
        retained = href in public_urls or href in md_urls or urljoin(url, href) in md_urls
        if retained:
            retained_counts[info["kind"]] += 1
        else:
            missing.append({"url": href, **info})
    result["html"] = {
        "source_scope": selector,
        "source_scope_is_site_specific": specific,
        "independent_source_decoding": decoding_basis,
        "resource_links_expected_in_scope": len(expected),
        "resource_links_retained_in_markdown_or_public_resources": len(expected) - len(missing),
        "expected_resource_kinds": dict(Counter(item["kind"] for item in expected.values())),
        "retained_resource_kinds": dict(retained_counts),
        "missing_resource_examples": missing[:12],
    }
    if decoding_basis == "unlabelled_legacy_windows1252_review_required":
        add_issue(result, "legacy_encoding_needs_review", "Source has no usable declared charset and is not valid UTF-8; audit assumes Windows-1252 pending source comparison.")
    if missing:
        add_issue(result, "resource_link_loss", {"count": len(missing), "scope": selector,
                                               "explicit_output_cap": page.get("resources_truncated", False)})
    for node in list(scope.xpath('.//script|.//style|.//nav|.//footer|.//form|.//noscript')):
        if node.getparent() is not None:
            node.drop_tree()
    headings = list(dict.fromkeys(" ".join(node.text_content().split()) for node in scope.xpath('.//h1|.//h2|.//h3|.//h4') if node.text_content().strip()))
    missing_headings = [value for value in headings if normalized_text(value) not in text
                        and normalized_text(value) not in normalized_text(page.get("title", ""))]
    result["html"].update(source_heading_count=len(headings), missing_heading_count=len(missing_headings),
                          missing_heading_examples=missing_headings[:10])
    if missing_headings and (specific or len(missing_headings) >= 3):
        add_issue(result, "heading_omission", {"count": len(missing_headings), "scope": selector})
    paragraphs = []
    for node in scope.xpath('.//p|.//li'):
        value = normalized_text(node.text_content())
        words = value.split()
        if len(words) >= 18:
            paragraphs.append(" ".join(words[:12]))
    paragraphs = list(dict.fromkeys(paragraphs))
    probes = paragraphs if len(paragraphs) <= 60 else [paragraphs[round(i * (len(paragraphs) - 1) / 59)] for i in range(60)]
    missing_probes = [value for value in probes if value not in text]
    result["html"].update(paragraph_lead_probes=len(probes), paragraph_lead_probes_missing=len(missing_probes),
                          missing_paragraph_lead_examples=missing_probes[:5])
    if missing_probes and (specific or len(missing_probes) > max(2, len(probes) // 4)):
        add_issue(result, "paragraph_omission_signal", {"missing": len(missing_probes), "tested": len(probes), "scope": selector})
    source_pre = scope.xpath('.//pre')
    code_missing = [i + 1 for i, node in enumerate(source_pre) if node.text_content().strip() not in markdown]
    result["html"].update(source_pre_blocks=len(source_pre), exact_code_blocks_missing=code_missing)
    if code_missing:
        add_issue(result, "code_block_changed_or_missing", code_missing)
    math_nodes = tree.xpath('//*[local-name()="math"]|//script[starts-with(@type,"math/tex")]|//*[@data-tex]')
    result["html"]["source_math_markup_nodes_documentwide"] = len(math_nodes)
    if math_nodes and not page.get("quality", {}).get("math_count"):
        add_issue(result, "math_markup_not_reported", {"nodes": len(math_nodes), "scope": "whole_document_may_include_navigation"})
    scripts = scope.xpath('.//sup|.//sub')
    result["html"]["source_sup_sub_nodes_in_scope"] = len(scripts)
    if scripts and not page.get("quality", {}).get("math_count"):
        add_issue(result, "sup_sub_markup_needs_comparison", {"nodes": len(scripts), "may_be_math_or_footnotes": True})
    citation_authors = tree.xpath('//meta[translate(@name,"CITATION_AUTHOR","citation_author")="citation_author"]/@content')
    result["html"]["citation_author_tags"] = len(citation_authors)
    if citation_authors and len(page.get("authors", [])) != len(set(citation_authors)):
        add_issue(result, "citation_author_count_mismatch", {"source": len(set(citation_authors)), "output": len(page.get("authors", []))})
    result["html"]["source_title"] = " ".join(tree.xpath('//title/text()'))[:500]
    source_title = result["html"]["source_title"].lower()
    if any(term in source_title for term in ("just a moment", "access denied", "checking your browser", "page not found", "web login service")):
        add_issue(result, "suspected_interstitial_or_error", source_title)


def pdf_diagnostics(raw_path: Path, page: dict, result: dict) -> None:
    reader = PdfReader(raw_path, strict=False)
    count = len(reader.pages)
    text = page.get("markdown", "")
    page_numbers = [int(value) for value in re.findall(r"^## Page (\d+)\s*$", text, re.M)]
    metadata = reader.metadata or {}
    result["pdf"] = {
        "source_page_count": count,
        "extracted_page_marker_count": len(page_numbers),
        "last_extracted_page": max(page_numbers) if page_numbers else None,
        "missing_page_markers": sorted(set(range(1, count + 1)) - set(page_numbers)),
        "metadata_title_present": bool(str(metadata.get("/Title", "")).strip()),
        "metadata_author_present": bool(str(metadata.get("/Author", "")).strip()),
        "visual_layout_checked_by_this_script": False,
    }
    if result["pdf"]["missing_page_markers"]:
        add_issue(result, "pdf_pages_without_text", result["pdf"]["missing_page_markers"])
    if result["pdf"]["metadata_author_present"] and not page.get("authors"):
        add_issue(result, "pdf_metadata_author_omitted", str(metadata.get("/Author", ""))[:300])
    if not any(any(term in warning.lower() for term in ("formula", "math", "수식")) for warning in page.get("warnings", [])):
        add_issue(result, "pdf_math_limit_not_disclosed", "PDF text does not establish formula or figure fidelity.")


def inspect(row: dict) -> dict:
    result = {"id": row.get("id"), "url": row.get("original_url"), "collection_status": row.get("status"),
              "discipline": row.get("discipline"), "content_kind": row.get("content_kind"),
              "diagnostics": [], "model_reviewed_by_this_script": False}
    if row.get("status") not in {"success", "reprocessed"} or not row.get("output_path"):
        result.update(status="unavailable", error=row.get("error"), raw_available=bool(row.get("raw_path")))
        return result
    raw_path = ROOT / row["raw_path"]
    output_path = ROOT / row["output_path"]
    raw = raw_path.read_bytes()
    page = json.loads(output_path.read_text(encoding="utf-8"))
    text = page.get("markdown", "")
    raw_hash = hashlib.sha256(raw).hexdigest()
    text_hash = hashlib.sha256(normalized_text(text).encode("utf-8")).hexdigest()
    result.update(status="audited", raw_sha256=raw_hash, normalized_text_sha256=text_hash,
                  raw_bytes=len(raw), output_path=row["output_path"], content_chars=len(text),
                  engine=page.get("engine"), title=page.get("title"), authors=page.get("authors", []),
                  published_at=page.get("published_at"), date_provenance=page.get("date_provenance"),
                  runtime_quality=page.get("quality"), warnings=page.get("warnings", []),
                  replacement_characters=text.count("\ufffd"), long_response_requires_pagination=len(text) > 60000,
                  resource_count=page.get("resource_count", len(page.get("resources", []))),
                  resources_truncated=page.get("resources_truncated", False))
    if raw_hash != row.get("raw_sha256"):
        add_issue(result, "raw_hash_mismatch", "Saved source bytes differ from manifest", severity="error")
    if not text.strip():
        add_issue(result, "empty_success", "No substantive text", severity="error")
    elif len(text) < 300:
        add_issue(result, "short_content", len(text))
    if text.count("\ufffd"):
        add_issue(result, "replacement_characters", text.count("\ufffd"))
    controls = Counter(f"U+{ord(char):04X}" for char in text if ord(char) < 32 and char not in "\n\r\t")
    result["unexpected_control_characters"] = dict(controls)
    if controls:
        add_issue(result, "unexpected_control_characters", dict(controls))
    if "LOCALCRAWLERPROTECTED" in text:
        add_issue(result, "leaked_protection_marker", "Extractor placeholder remains", severity="error")
    if page.get("content_chars") is not None and page["content_chars"] != len(text) and not page.get("truncated"):
        add_issue(result, "length_metadata_mismatch", {"declared": page["content_chars"], "actual": len(text)}, severity="error")
    for key in ("url", "final_url", "fetched_at", "engine", "title"):
        if not page.get(key):
            add_issue(result, "provenance_field_missing", key)
    if page.get("published_at") and not page.get("date_provenance"):
        add_issue(result, "publication_date_without_provenance", page["published_at"])
    if page.get("quality", {}).get("source_reviewed") is True:
        add_issue(result, "runtime_claims_source_review", "Heuristic extraction must not impersonate model review", severity="error")
    mime = row.get("content_type", "").split(";", 1)[0].lower()
    if raw.startswith(b"%PDF-"):
        pdf_diagnostics(raw_path, page, result)
    elif mime == "text/plain" or page.get("engine") == "text":
        exact = decode_file(raw).strip() == text.strip()
        result["plain_text"] = {"exact_decoded_body_preserved": exact}
        if not exact:
            add_issue(result, "plain_text_changed", "Decoded source differs from output", severity="error")
    elif mime in {"text/html", "application/xhtml+xml", ""}:
        html_diagnostics(raw, page, row.get("final_url") or row["original_url"], result)
    else:
        add_issue(result, "content_type_not_audited", mime)
    baseline = row.get("original_output_path")
    if baseline and (ROOT / baseline).exists():
        original = json.loads((ROOT / baseline).read_text(encoding="utf-8"))
        result["baseline_comparison"] = {
            "original_content_chars": len(original.get("markdown", "")),
            "content_chars_change": len(text) - len(original.get("markdown", "")),
            "original_published_at": original.get("published_at"),
            "original_author_count": len(original.get("authors", [])),
        }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", default="docs/research/reparsed-samples.json")
    parser.add_argument("--output", default="docs/research/corpus-audit.json")
    args = parser.parse_args()
    manifest_path = ROOT / args.manifest
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    results = []
    for row in manifest["samples"]:
        try:
            results.append(inspect(row))
        except Exception as exc:
            results.append({"id": row.get("id"), "url": row.get("original_url"), "status": "audit_error",
                            "diagnostics": [{"code": "audit_error", "severity": "error", "detail": f"{type(exc).__name__}: {exc}"}],
                            "model_reviewed_by_this_script": False})
    raw_groups, text_groups = defaultdict(list), defaultdict(list)
    for result in results:
        if result.get("raw_sha256"):
            raw_groups[result["raw_sha256"]].append(result["id"])
        if result.get("normalized_text_sha256"):
            text_groups[result["normalized_text_sha256"]].append(result["id"])
    report = {
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "manifest": manifest_path.relative_to(ROOT).as_posix(),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "auditor_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "extraction_revision": manifest.get("extraction_revision_sha256", manifest.get("extraction_revision")),
        "method": "Deterministic offline diagnostics; site scopes or stated generic heuristics. No network, no semantic certification, no model review.",
        "summary": {
            "manifest_rows": len(results), "statuses": dict(Counter(r["status"] for r in results)),
            "unique_successful_raw_hashes": len(raw_groups),
            "unique_normalized_text_hashes": len(text_groups),
            "diagnostic_counts": dict(Counter(d["code"] for r in results for d in r["diagnostics"])),
            "successful_documents_with_diagnostics": sum(bool(r["diagnostics"]) for r in results if r["status"] == "audited"),
            "engines": dict(Counter(r.get("engine") for r in results if r["status"] == "audited")),
            "long_documents": sum(r.get("long_response_requires_pagination", False) for r in results),
        },
        "duplicate_raw_groups": [ids for ids in raw_groups.values() if len(ids) > 1],
        "duplicate_normalized_text_groups": [ids for ids in text_groups.values() if len(ids) > 1],
        "limits": ["Generic source scopes may include navigation; omissions are review signals, not automatic failures.",
                   "URL presence does not mean the linked resource was fetched.",
                   "PDF page markers and Unicode health do not establish math, figure or table correctness.",
                   "Runtime quality fields are heuristics; this script never sets source_reviewed."],
        "results": results,
    }
    destination = ROOT / args.output
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=True))


if __name__ == "__main__":
    main()
