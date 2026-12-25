"""Independent offline diagnostics for a frozen expansion JSONL snapshot.

Signals require adjudication. This does not turn metadata, parser success,
or a body-length threshold into semantic verification or target admission.
"""

from __future__ import annotations

import argparse
import hashlib
from html import unescape
from io import BytesIO
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from lxml import etree, html

ROOT = Path(__file__).resolve().parents[1]
AUDITS = ROOT / "docs/research/expansion/audits"
MAX_PARSE_BYTES = 12 * 1024 * 1024
DETAIL_LIMIT = 40


def hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def words(value):
    value = unescape(value)
    value = re.sub(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])", r"\1", value)
    value = re.sub(r"\[([^\]]*)\]\([^\s)]*\)", r"\1", value)
    # A mathematical '< 0.05' must not consume prose up to the next HTML tag.
    value = re.sub(r"</?[A-Za-z][A-Za-z0-9:_-]*(?:\s[^<>]*?)?/?>", " ", value)
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def local_name(node):
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def primary_walk(node):
    """Traverse only the selected article, excluding embedded response works."""
    yield node
    for child in node:
        if local_name(child) not in {"sub-article", "response"}:
            yield from primary_walk(child)


def text_of(node):
    return "".join(node.itertext())


def child_named(node, name):
    return next((child for child in node if local_name(child) == name), None)


def compact_missing(values):
    return {"count": len(values), "examples": values[:DETAIL_LIMIT],
            "examples_truncated": len(values) > DETAIL_LIMIT}


def asset_href(node):
    return node.get("{http://www.w3.org/1999/xlink}href") or node.get("href")


def anchor_missing(source_text, output_words):
    tokens = words(source_text).split()
    if len(tokens) < 8:
        return False
    # Prefix/suffix anchors tolerate inline citations, emphasis and XML markup.
    # A mismatch is a review signal, never a content-loss verdict by itself.
    size = min(12, len(tokens))
    return " ".join(tokens[:size]) not in output_words or " ".join(tokens[-size:]) not in output_words


def jats_diagnostics(raw, page):
    """Independent raw-XML traversal. Does not call the production JATS parser."""
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True,
                             recover=False, huge_tree=False)
    try:
        root = etree.fromstring(raw, parser=parser)
        if any(isinstance(node, etree._Entity) for node in root.iter()):
            return {"status": "xml_entity_rejected"}
    except (etree.XMLSyntaxError, ValueError):
        return {"status": "xml_invalid_or_parser_bound"}
    articles = [root] if local_name(root) == "article" else [n for n in root if local_name(n) == "article"]
    if len(articles) != 1:
        return {"status": "primary_article_ambiguous", "direct_article_count": len(articles)}
    article = articles[0]
    nodes = list(primary_walk(article))
    if len(nodes) > 100_000:
        return {"status": "xml_node_budget", "nodes": len(nodes)}
    body = child_named(article, "body")
    body_nodes = list(primary_walk(body)) if body is not None else []
    counts = Counter(local_name(node) for node in nodes)
    body_counts = Counter(local_name(node) for node in body_nodes)
    markdown = page.get("markdown", "")
    output_words = words(markdown)
    serialized = unescape(json.dumps(page, ensure_ascii=False))
    serialized_words = words(serialized)
    # Markdownify escapes punctuation in destinations (e.g. paper\_table.webp).
    # Search the decoded Markdown as well as structured, literal href fields.
    decoded_markdown = re.sub(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\]\\^_`{|}~])", r"\1", unescape(markdown))
    parsed_ids = {key: {str(item.get("id")) for item in page.get(key, [])
                        if isinstance(item, dict) and item.get("id")}
                  for key in ("figures", "tables", "sections", "references", "math")}
    anchors = set(re.findall(r"(?:id|name)=[\"']([^\"']+)", markdown))
    class_names = {"fig": "figures", "table-wrap": "tables", "ref": "references",
                   "disp-formula": "math", "inline-formula": "math"}
    missing_ids = []
    for node in nodes:
        tag, identity = local_name(node), node.get("id")
        if tag in class_names and identity and identity not in parsed_ids[class_names[tag]] and not (tag.endswith("formula") and identity in anchors):
            missing_ids.append({"kind": tag, "id": identity})
    for node in body_nodes:
        if local_name(node) == "sec" and node.get("id") and node.get("id") not in parsed_ids["sections"]:
            missing_ids.append({"kind": "body/sec", "id": node.get("id")})
    body_paragraphs = []
    prose_paragraphs = []
    missing_paragraphs = []
    for node in body_nodes:
        if local_name(node) != "p":
            continue
        body_paragraphs.append(node)
        ancestors = {local_name(parent) for parent in node.iterancestors()}
        if ancestors & {"fig", "table-wrap", "caption", "fn", "supplementary-material", "boxed-text"}:
            continue
        if any(local_name(child) == "p" for child in node.iterdescendants()):
            # Outer list-containing paragraphs are not atomic prose; their
            # nested leaf paragraphs are checked separately, without synthetic
            # joins or Markdown's generated list numbers.
            continue
        prose_paragraphs.append(node)
        if anchor_missing(text_of(node), output_words):
            missing_paragraphs.append({"id": node.get("id"), "text_sha256": sha(text_of(node).encode()),
                                       "characters": len(text_of(node))})
    asset_nodes = [node for node in nodes if local_name(node) in {"graphic", "inline-graphic", "media", "supplementary-material"} and asset_href(node)]
    assets = list(dict.fromkeys(asset_href(node) for node in asset_nodes))
    missing_assets = [href for href in assets if href not in serialized and href not in decoded_markdown]
    image_only_tables = []
    missing_alt = []
    missing_notes = []
    for node in nodes:
        tag = local_name(node)
        if tag == "table-wrap":
            descendants = list(primary_walk(node))
            if not any(local_name(n) == "table" for n in descendants) and any(local_name(n) in {"graphic", "media"} for n in descendants):
                image_only_tables.append({"id": node.get("id"),
                                          "asset_hrefs": [asset_href(n) for n in descendants if asset_href(n)],
                                          "output_record_present": node.get("id") in parsed_ids["tables"]})
        if tag == "alt-text" and anchor_missing(text_of(node), serialized_words):
            parent = next((p for p in node.iterancestors() if local_name(p) in {"fig", "table-wrap", "inline-formula", "disp-formula"}), None)
            missing_alt.append({"parent_kind": local_name(parent) if parent is not None else None,
                                "parent_id": parent.get("id") if parent is not None else None,
                                "characters": len(text_of(node)), "text_sha256": sha(text_of(node).encode())})
        if tag == "fn" and anchor_missing(text_of(node), output_words):
            missing_notes.append({"id": node.get("id"), "text_sha256": sha(text_of(node).encode())})
    references = set(re.findall(r"\]\(#([^\s)]+)\)", markdown))
    references.update(re.findall(r"href=[\"']#([^\"']+)", markdown))
    source_ids = {node.get("id") for node in nodes if node.get("id")}
    broken = sorted((references & source_ids) - anchors)
    source_body_rids = {rid for node in body_nodes if local_name(node) == "xref" for rid in node.get("rid", "").split()}
    missing_source_calls = sorted((source_body_rids & source_ids) - references)
    doi_links = []
    for node in nodes:
        href = asset_href(node) or ""
        if local_name(node) == "ext-link" and node.get("ext-link-type") == "doi" and href.startswith("10."):
            wrongly_joined = urljoin(page.get("url", ""), href)
            if wrongly_joined and wrongly_joined in serialized and not wrongly_joined.startswith("https://doi.org/"):
                doi_links.append({"source_doi": href, "observed_incorrect_url": wrongly_joined})
    front = child_named(article, "front")
    meta = child_named(front, "article-meta") if front is not None else None
    identifiers = {}
    dates = []
    if meta is not None:
        for node in meta:
            if local_name(node) == "article-id":
                identifiers.setdefault(node.get("pub-id-type", "unknown"), []).append(text_of(node).strip())
            if local_name(node) == "pub-date":
                dates.append({"attributes": dict(node.attrib), "parts": {local_name(c): text_of(c).strip() for c in node}})
    return {"status": "checked", "primary_body_present": body is not None,
            "article_type": article.get("article-type"), "source_identifiers": identifiers, "source_dates": dates,
            "primary_counts": {name: counts[name] for name in ["fig", "table-wrap", "table", "ref", "fn", "supplementary-material", "disp-formula", "inline-formula", "math", "graphic", "media", "xref"]},
            "primary_body_counts": {"all_p": len(body_paragraphs), "prose_p_excluding_caption_table_note_box": len(prose_paragraphs),
                                    "sec": body_counts["sec"], "disp-quote": body_counts["disp-quote"]},
            "parsed_counts": {key: len(page.get(key, [])) for key in parsed_ids},
            "declared_body_paragraph_count": page.get("body_paragraph_count"),
            "missing_structural_ids": compact_missing(missing_ids),
            "paragraph_anchor_signals": compact_missing(missing_paragraphs),
            "source_asset_count": len(assets), "unrepresented_asset_hrefs": compact_missing(missing_assets),
            "image_only_tables": compact_missing(image_only_tables),
            "alt_text_anchor_signals": compact_missing(missing_alt),
            "footnote_anchor_signals": compact_missing(missing_notes),
            "unresolved_markdown_local_links": compact_missing(broken),
            "source_body_xref_callouts_not_in_markdown_links": compact_missing(missing_source_calls),
            "source_body_xref_targets_missing_in_original": compact_missing(sorted(source_body_rids - source_ids)),
            "doi_links_joined_to_api_path": compact_missing(doi_links),
            "comparison_note": "Independent primary-article traversal excludes sub-article/response. Prose checks use leaf paragraphs, excluding captions/tables/notes/boxes. Counts have explicit scopes; discrepancies and text anchors require adjudication, not automatic failure."}


def html_diagnostics(raw, page, url):
    declared = re.search(br"charset\s*=\s*['\"]?([A-Za-z0-9_-]+)", raw[:8192], re.I)
    encoding = declared[1].decode("ascii") if declared else "utf-8"
    try:
        decoded = raw.decode(encoding)
    except (UnicodeError, LookupError):
        decoded = raw.decode("utf-8", errors="replace")
        encoding = "utf8_replacement_review_required"
    try:
        tree = html.fromstring(decoded, parser=html.HTMLParser(no_network=True, huge_tree=False))
    except (etree.ParserError, ValueError):
        return {"status": "html_parse_error"}
    host = urlsplit(url).hostname or ""
    if host in {"openstax.org", "www.openstax.org"}:
        candidates = tree.xpath('//*[@data-book-content="true"]')
        scope = candidates[0] if candidates else tree
        scope_basis = "data-book-content" if candidates else "document_fallback"
    else:
        candidates = tree.xpath("//main|//article")
        scope = max(candidates, key=lambda n: len(n.text_content())) if candidates else tree
        scope_basis = "longest_main_or_article" if candidates else "document_fallback"
    output_words = words(page.get("markdown", ""))
    counts = {key: len(scope.xpath(".//" + key)) for key in ["p", "h1", "h2", "h3", "figure", "table", "img", "math"]}
    source_images = {urljoin(url, item.get("src")) for item in scope.xpath(".//img[@src]") if item.get("src")}
    output_image_text = json.dumps(page.get("images", []), ensure_ascii=False) + page.get("markdown", "")
    missing_images = sorted(image for image in source_images if image not in output_image_text)
    anchors = scope.xpath(".//a[@href]")
    linked_text_chars = sum(len(a.text_content().strip()) for a in anchors)
    source_text_chars = len(scope.text_content().strip())
    card_count = len(scope.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," card ") or contains(@class,"gallery")]'))
    result = {"status": "checked", "decoding_basis": encoding, "scope": scope_basis,
              "scope_is_heuristic": scope_basis != "data-book-content", "source_counts": counts,
              "source_link_count": len(anchors), "link_text_share": round(linked_text_chars / max(source_text_chars, 1), 4),
              "card_or_gallery_nodes": card_count, "unrepresented_image_urls": compact_missing(missing_images)}
    if host in {"openstax.org", "www.openstax.org"}:
        result["openstax"] = {"raw_source_page_id": scope.get("id"), "raw_classes": scope.get("class"),
                              "raw_uuid_key": scope.get("data-uuid-key"), "output_source_unit": page.get("source_unit"),
                              "chapter_completeness_certified": False}
    if host in {"korean.go.kr", "www.korean.go.kr"} and "/nkview/nklife/" in url:
        hidden = tree.xpath('//*[@id or @name][contains(translate(@style," ",""),"display:none") or contains(translate(@style," ",""),"visibility:hidden")]')
        missing = [{"id": n.get("id") or n.get("name"), "text_sha256": sha(n.text_content().encode())}
                   for n in hidden if anchor_missing(n.text_content(), output_words)]
        result["nikl"] = {"hidden_note_candidates": len(hidden), "hidden_note_anchor_signals": compact_missing(missing),
                          "note": "Hidden source notes are candidate authored content; this does not classify arbitrary hidden UI as necessary prose."}
    return result


def pdf_diagnostics(raw, page):
    """Read bounded PDF page tree only; never extract/render content streams."""
    from pypdf import PdfReader, apply_configuration

    markers = [int(value) for value in re.findall(r"^## Page ([1-9][0-9]*)\s*$", page.get("markdown", ""), re.M)]
    result = {"page_markers": markers, "declared_page_count": page.get("page_count"),
              "visual_certification": False, "text_extraction_rerun": False}
    try:
        with apply_configuration(maximum_declared_stream_length=MAX_PARSE_BYTES,
                                 zlib_maximum_output_length=8 * 1024 * 1024,
                                 stream_decoding_work_maximum_length=16 * 1024 * 1024,
                                 page_tree_maximum_entries=3000, page_tree_maximum_page_entries=30_000,
                                 jbig2dec_binary=None):
            reader = PdfReader(BytesIO(raw), strict=False)
            count = len(reader.pages)
        result.update(status="checked", source_page_tree_count=count,
                      missing_page_markers=[n for n in range(1, min(count, 3000) + 1) if n not in set(markers)],
                      repeated_page_markers=sorted(k for k, v in Counter(markers).items() if v > 1),
                      out_of_range_page_markers=[n for n in markers if n > count],
                      declared_count_matches=count == page.get("page_count"))
    except Exception as error:
        result.update(status="page_tree_unavailable", error_type=type(error).__name__)
    return result


def archive_compare(connection, row, page):
    expected = archive_expected(row)
    if expected is False:
        return {"status": "not_expected_by_retained_archive_policy", "expected_member": False,
                "note": "The reviewed staging archive intentionally excludes rejected, ineligible, nonrepresentative and identity-blocked captures."}
    candidates = ([page["url"]] if expected is True and isinstance(page.get("url"), str)
                  else list(dict.fromkeys(value for value in [page.get("url"), row.get("final_url"), row.get("canonical_url"), row.get("original_url")] if isinstance(value, str))))
    for url in candidates:
        stored = connection.execute(
            "SELECT length(CAST(payload AS BLOB)),CASE WHEN length(CAST(payload AS BLOB))<=? THEN payload END,"
            "CASE WHEN length(CAST(markdown AS BLOB))<=? THEN markdown END FROM archive_pages WHERE url=?",
            (MAX_PARSE_BYTES, MAX_PARSE_BYTES, url)).fetchone()
        if stored is None:
            continue
        if stored[0] > MAX_PARSE_BYTES:
            return {"status": "payload_above_audit_budget", "matched_url": url}
        try:
            payload = json.loads(stored[1])
        except (ValueError, TypeError):
            return {"status": "stored_payload_invalid", "matched_url": url}
        if not isinstance(payload, dict):
            return {"status": "stored_payload_invalid", "matched_url": url}
        fields = (sorted((set(page) | set(payload)) - {"cached"}) if expected is True else
                  ["markdown", "title", "authors", "published_at", "identifiers", "sections", "figures", "tables", "math", "references", "source_unit"])
        differences = [key for key in fields if page.get(key) != payload.get(key)]
        column_matches = stored[2] == payload.get("markdown")
        if not column_matches:
            differences.append("archive_markdown_column_vs_payload")
        return {"status": ("retained_payload_match" if not differences else "retained_payload_mismatch") if expected is True else "same_checked_fields" if not differences else "stored_revision_differs_review",
                "matched_url": url, "different_fields": differences,
                "comparison_scope": "complete_payload_except_cached" if expected is True else "selected_content_fields",
                "matched_capture_id": payload.get("capture_id"), "expected_member": expected,
                "markdown_column_matches_payload": column_matches,
                "stored_markdown_sha256": sha(str(payload.get("markdown", "")).encode()),
                "note": "Finalized reviewed staging must match this exact capture." if expected is True else "Read-only current DB snapshot versus frozen output; a later parser revision is not automatically a round-trip defect."}
    return {"status": "expected_retained_member_missing" if expected else "not_present_at_checked_urls",
            "expected_member": expected}


def archive_expected(row):
    if "retained_work_representative" not in row:
        return None
    return (row.get("status") == "success" and row.get("fulltext_eligible") is True
            and row.get("retained_work_representative") is True and not row.get("pending_identity_review")
            and row.get("bibliographic_identity") != "conflict")


def historical_checks(row, root):
    """Check nested replay anchors without recategorizing old loss as new damage."""
    source = row.get("historical_artifacts")
    if not isinstance(source, dict):
        return None
    checks = {}
    for kind in ("raw", "page", "text"):
        item = source.get(kind, {})
        if not isinstance(item, dict):
            checks[kind] = {"status": "invalid_history_shape"}
            continue
        check = {"recorded_status": item.get("status"), "path": item.get("path"),
                 "recorded_sha256": item.get("recorded_sha256"),
                 "replay_observed_sha256": item.get("current_sha256")}
        if not item.get("path"):
            check["status"] = "not_recorded"
        else:
            try:
                path = (root / item["path"]).resolve()
                if not path.is_relative_to(root.resolve()):
                    check["status"] = "outside_workspace"
                elif not path.is_file():
                    check["status"] = "missing"
                    if item.get("current_sha256"):
                        check["matches_replay_observation"] = False
                else:
                    actual = hash_file(path)
                    check.update(actual_sha256=actual,
                                 matches_replay_observation=actual == item.get("current_sha256") if item.get("current_sha256") else None,
                                 matches_original_record=actual == item.get("recorded_sha256") if item.get("recorded_sha256") else None,
                                 status="checked")
            except (OSError, ValueError, TypeError) as error:
                check.update(status="unreadable", error_type=type(error).__name__)
        checks[kind] = check
    original = source.get("original_parser_bytes") or {}
    checks["original_parser_bytes"] = {"status": original.get("status"),
                                       "original_page_path": original.get("original_page_path"),
                                       "original_page_sha256": original.get("original_page_sha256"),
                                       "known_loss_is_historical": original.get("status") == "historical_first_event_bytes_lost"}
    return checks


def sha(value):
    return hashlib.sha256(value).hexdigest()


def audit_row(row, root=ROOT, archive=None):
    nested_lineage = row.get("original_extraction_lineage")
    canonical_replay = isinstance(nested_lineage, dict) and isinstance(row.get("historical_artifacts"), dict)
    result = {
        "id": row.get("id"), "discipline": row.get("discipline"),
        "capture_status": row.get("status"),
        "collector_fulltext_eligible": row.get("fulltext_eligible", False),
        "parser_revision": row.get("replay_parser_revision_sha256") or row.get("parser_revision_sha256"),
        "source_family": row.get("source_family"), "publisher": row.get("publisher"),
        "source_family_basis": row.get("source_family_basis"),
        "source_channel": row.get("source_channel"), "primary_source_genre": row.get("primary_source_genre"),
        "work_id": row.get("work_id"), "course": row.get("course"),
        "artifacts": {}, "integrity_errors": [], "review_signals": [], "provenance_gaps": [],
        "scope_class": "baseline" if row.get("baseline") else "expansion",
        "content_role": row.get("content_role"), "full_text_eligibility": row.get("full_text_eligibility"),
        "admission_reason": row.get("admission_reason"), "exclusion_reason": row.get("exclusion_reason"),
        "reparse_status": row.get("reparse_status"),
        "retained_work_representative": row.get("retained_work_representative"),
        "archive_expected_member": archive_expected(row),
        "capture_provenance": {key: row.get(key) for key in ["run_id", "fetched_at", "attempted_at", "parser_revision_sha256", "collection_revision_sha256", "configuration_sha256"]},
        "replay_provenance": {key: row.get(key) for key in ["original_capture_id", "original_page_path", "original_page_sha256", "reprocessed_at", "replay_parser_revision_sha256"]},
    }
    if canonical_replay:
        result["historical_artifact_checks"] = historical_checks(row, root)
        result["original_extraction_lineage"] = {key: nested_lineage.get(key) for key in [
            "id", "status", "parser_revision_sha256", "replay_parser_revision_sha256", "fetched_at", "reprocessed_at",
            "raw_path", "raw_sha256", "page_path", "page_sha256", "text_path", "text_sha256", "original_page_path", "original_page_sha256"]}
    if not row.get("id"):
        result["integrity_errors"].append("manifest_id_missing")
    if row.get("status") == "success":
        if not result["parser_revision"]:
            result["provenance_gaps"].append("successful_capture_parser_revision_not_recorded")
        if not row.get("fetched_at"):
            result["provenance_gaps"].append("successful_capture_time_not_recorded")
    if row.get("replay_parser_revision_sha256") and row.get("status") == "success":
        required = ["original_capture_id", "reprocessed_at"] if canonical_replay else ["original_capture_id", "original_page_path", "original_page_sha256", "reprocessed_at"]
        if not all(row.get(key) for key in required):
            result["provenance_gaps"].append("replay_lineage_incomplete")
    data = {}
    for kind in ["raw", "page", "text", "original_page"]:
        if canonical_replay and kind == "original_page":
            continue  # Nested historical state is checked and reported separately.
        path = row.get(kind + "_path")
        if not path:
            continue
        try:
            resolved = (root / path).resolve()
            if not resolved.is_relative_to(root.resolve()):
                result["integrity_errors"].append(kind + "_path_outside_workspace")
                continue
            size = resolved.stat().st_size
            actual = hash_file(resolved)
            expected = row.get(kind + "_sha256")
            result["artifacts"][kind] = {"path": path, "sha256": actual, "bytes": size, "expected_sha256": expected,
                                         "hash_matches": actual == expected if expected else None}
            if expected and actual != expected:
                result["integrity_errors"].append(kind + "_hash_mismatch")
            elif not expected:
                result["provenance_gaps"].append(kind + "_expected_hash_not_recorded")
            if kind != "original_page" and size <= MAX_PARSE_BYTES:
                data[kind] = resolved.read_bytes()
                if sha(data[kind]) != actual:
                    result["integrity_errors"].append(kind + "_changed_during_audit")
            elif kind != "original_page":
                result["review_signals"].append(kind + "_above_audit_parse_budget")
        except OSError as error:
            result["integrity_errors"].append(f"{kind}_unreadable:{type(error).__name__}")
    if row.get("status") == "success" and ("raw" not in result["artifacts"] or "page" not in result["artifacts"]):
        result["integrity_errors"].append("success_missing_raw_or_output")
    if "page" not in data:
        if row.get("reparse_status") == "rejected" and not row.get("page_path") and not row.get("text_path"):
            result["output_state"] = "replay_rejected_no_output_expected"
        if archive is not None and archive_expected(row) is False:
            result["archive_roundtrip"] = archive_compare(archive, row, {})
        return result
    try:
        page = json.loads(data["page"])
    except (UnicodeDecodeError, json.JSONDecodeError):
        result["integrity_errors"].append("output_json_invalid")
        return result
    if not isinstance(page, dict):
        result["integrity_errors"].append("output_json_not_object")
        return result
    if canonical_replay:
        expected_fields = {"capture_id": row.get("id"), "raw_sha256": row.get("raw_sha256"),
                           "extraction_revision_sha256": row.get("replay_parser_revision_sha256"),
                           "fetched_at": row.get("fetched_at")}
        result["replay_capture_link_checks"] = {key: {"expected": value, "observed": page.get(key), "matches": value is not None and page.get(key) == value}
                                                for key, value in expected_fields.items()}
        if any(not check["matches"] for check in result["replay_capture_link_checks"].values()):
            result["integrity_errors"].append("replay_page_capture_link_disagrees")
    markdown = page.get("markdown", page.get("text", ""))
    if not isinstance(markdown, str):
        result["integrity_errors"].append("output_text_not_string")
        return result
    result["characters"] = len(markdown)
    result["output_markdown_sha256"] = sha(markdown.encode())
    result["literal_identity_check"] = {"algorithm": "sha256_exact_utf8_markdown_v1",
                                        "observed_sha256": result["output_markdown_sha256"],
                                        "declared_sha256": row.get("literal_body_sha256"),
                                        "matches": result["output_markdown_sha256"] == row.get("literal_body_sha256") if row.get("literal_body_sha256") else None,
                                        "normalization_applied": False}
    if row.get("literal_body_sha256") and row.get("literal_body_hash_algorithm") not in {None, "sha256_exact_utf8_markdown_v1"}:
        result["provenance_gaps"].append("unrecognized_literal_body_hash_algorithm")
    if row.get("literal_body_sha256") and row["literal_body_sha256"] != result["output_markdown_sha256"]:
        result["integrity_errors"].append("literal_utf8_body_hash_disagrees")
    result["observed_normalized_markdown_sha256"] = sha(re.sub(r"\s+", " ", unicodedata.normalize("NFKC", markdown)).strip().encode())
    is_jats = page.get("engine") == "jats"
    literal_policy = (row.get("literal_body_hash_algorithm") == "sha256_exact_utf8_markdown_v1"
                      or row.get("body_fingerprint_version") == "literal-markdown-utf8-v2")
    expected_body_basis = (page["body_hash"] if is_jats and page.get("body_hash")
                           else result["output_markdown_sha256"] if literal_policy
                           else result["observed_normalized_markdown_sha256"])
    result["body_hash_check"] = {"manifest_hash": row.get("normalized_body_sha256"),
                                 "compared_hash": expected_body_basis,
                                 "basis": "declared_jats_primary_body_hash" if is_jats and page.get("body_hash") else "independent_exact_utf8_markdown" if literal_policy else "legacy_NFKC_whitespace_diagnostic_only",
                                 "independent_recomputation": not (is_jats and page.get("body_hash")),
                                 "matches": row.get("normalized_body_sha256") == expected_body_basis if row.get("normalized_body_sha256") else None}
    if row.get("normalized_body_sha256") and row["normalized_body_sha256"] != expected_body_basis:
        result["integrity_errors"].append("normalized_body_hash_disagrees")
    result["document_type"] = row.get("document_type")
    result["engine"] = page.get("engine")
    if row.get("chars") is not None and row.get("chars") != len(markdown):
        result["integrity_errors"].append("manifest_characters_disagree")
    if "text" in data and data["text"] != markdown.encode():
        result["integrity_errors"].append("markdown_mirror_bytes_disagree")
    if not markdown.strip():
        result["review_signals"].append("empty_output")
    if not str(page.get("title", "")).strip():
        result["review_signals"].append("title_missing")
    result["unicode_signals"] = {
        "replacement_characters": markdown.count("\ufffd"),
        "c0_controls_excluding_whitespace": sum(ord(c) < 32 and c not in "\n\r\t" for c in markdown),
        "unassigned_characters": sum(unicodedata.category(c) == "Cn" for c in markdown),
        "private_use_characters": sum(unicodedata.category(c) == "Co" for c in markdown),
    }
    for key, count in result["unicode_signals"].items():
        if count:
            result["review_signals"].append(key)
    result["truncated_fields"] = [key for key, value in page.items() if key.endswith("_truncated") and value is True]
    if result["truncated_fields"]:
        result["review_signals"].append("bounded_field_truncation")
    result["quality"] = page.get("quality", {})
    result["warnings"] = page.get("warnings", [])
    result["primary_identifiers"] = page.get("identifiers")
    result["publisher_in_output"] = page.get("publisher")
    result["body_present"] = page.get("body_present")
    result["full_text"] = page.get("full_text")
    result["body_text_chars"] = page.get("body_text_chars")
    result["source_unit"] = page.get("source_unit")
    result["date_metadata"] = {"published_at": page.get("published_at"), "date_provenance": page.get("date_provenance"),
                               "publication_dates": page.get("publication_dates"), "article_type": page.get("article_type"),
                               "publication_type": row.get("publication_type"), "peer_review_status": row.get("peer_review_status")}
    if page.get("published_at") and not page.get("date_provenance"):
        result["provenance_gaps"].append("date_without_provenance")
    url_text = row.get("canonical_url") or row.get("final_url") or row.get("original_url") or ""
    if "raw" in data:
        try:
            if page.get("engine") == "jats" or row.get("document_type") == "jats_xml":
                result["source_comparison"] = jats_diagnostics(data["raw"], page)
                for key in ["missing_structural_ids", "paragraph_anchor_signals", "unrepresented_asset_hrefs", "alt_text_anchor_signals",
                            "footnote_anchor_signals", "unresolved_markdown_local_links", "doi_links_joined_to_api_path",
                            "source_body_xref_callouts_not_in_markdown_links"]:
                    if result["source_comparison"].get(key, {}).get("count"):
                        result["review_signals"].append("jats_" + key)
            elif row.get("document_type") == "pdf" or page.get("engine") in {"pypdf", "pdf_layout"}:
                result["source_comparison"] = pdf_diagnostics(data["raw"], page)
                for key in ["missing_page_markers", "repeated_page_markers", "out_of_range_page_markers"]:
                    if result["source_comparison"].get(key):
                        result["review_signals"].append("pdf_" + key)
            elif row.get("document_type") == "html" or "html" in row.get("content_type", ""):
                result["source_comparison"] = html_diagnostics(data["raw"], page, url_text)
        except Exception as error:
            result["source_comparison"] = {"status": "audit_source_check_error", "error_type": type(error).__name__}
        if result.get("source_comparison", {}).get("status") != "checked":
            result["review_signals"].append("source_comparison_not_completed")
    if archive is not None:
        result["archive_roundtrip"] = archive_compare(archive, row, page)
    if row.get("fulltext_eligible"):
        if row.get("content_role") != "main_text":
            result["review_signals"].append("eligible_role_not_main_text")
        if page.get("engine") == "jats" and not (page.get("body_present") and page.get("full_text")):
            result["review_signals"].append("eligible_jats_without_declared_body")
        if page.get("publisher") and row.get("publisher") != page["publisher"]:
            result["review_signals"].append("publisher_manifest_output_disagree")
        if not row.get("work_id"):
            result["review_signals"].append("canonical_work_identity_not_assigned")
        if not row.get("primary_source_genre") or not row.get("source_channel"):
            result["review_signals"].append("genre_or_channel_unassigned")
        if not row.get("publisher") and row.get("document_type") in ["pdf", "jats_xml"]:
            result["review_signals"].append("publisher_family_provenance_unresolved")
        url = urlsplit(row.get("final_url") or row.get("original_url") or "")
        if url.path in {"", "/"}:
            result["review_signals"].append("root_url_needs_admission_review")
        if re.search(r"(?:^|/)(?:search|tags?|category|categories|courses?|catalog|index|node|list)(?:/|\.|$)", url.path, re.I) and len(url.path.strip("/").split("/")) <= 2:
            result["review_signals"].append("listing_or_course_root_url_needs_admission_review")
        if re.search(r"(?:^|&)(?:page|pageindex|pageno|offset)=", url.query, re.I):
            result["review_signals"].append("listing_pagination_parameter_needs_review")
        source = result.get("source_comparison", {})
        if source.get("card_or_gallery_nodes", 0) >= 4 and source.get("link_text_share", 0) > .35:
            result["review_signals"].append("link_dense_card_gallery_needs_admission_review")
        if (page.get("source_unit") or {}).get("scope") == "single_source_page":
            result["review_signals"].append("source_page_not_certified_complete_chapter")
        if url.hostname == "oyc.yale.edu" and url.path.rstrip("/") == "/node":
            result["review_signals"].append("course_listing_template_needs_admission_review")
        if url.hostname == "ocw.mit.edu" and (url.path == "/" or "video_galleries" in url.path or "video-galleries" in url.path):
            result["review_signals"].append("homepage_or_video_gallery_needs_admission_review")
        if re.search(r"^(web login service|access denied|just a moment|sign in)\b", str(page.get("title", "")), re.I):
            result["review_signals"].append("interstitial_title_candidate")
    result["review_signals"] = list(dict.fromkeys(result["review_signals"]))
    return result


def canonical_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return None
        host = parsed.hostname.lower()
        if ":" in host:
            host = "[" + host + "]"
        if parsed.port and (parsed.scheme, parsed.port) not in {("http", 80), ("https", 443)}:
            host += ":" + str(parsed.port)
        return urlunsplit((parsed.scheme.lower(), host, parsed.path or "/", parsed.query, ""))
    except ValueError:
        return None


def arxiv_base(value):
    if not isinstance(value, str):
        return None
    text = re.sub(r"^arxiv:\s*", "", value.strip(), flags=re.I)
    if text.startswith(("https://", "http://")):
        parsed = urlsplit(text)
        host = (parsed.hostname or "").lower()
        if host != "arxiv.org" and not host.endswith(".arxiv.org"):
            return None
        found = re.fullmatch(r"/(?:abs|pdf|html)/(.+?)(?:\.pdf)?/?", parsed.path)
        if not found:
            return None
        text = found[1]
    found = re.fullmatch(r"(\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?", text, re.I)
    return found[1].lower() if found else None


def counter_label(value):
    return value if isinstance(value, str) and value else "unassigned" if value is None else "invalid_type:" + type(value).__name__


def identities(row, result):
    output = defaultdict(set)
    buckets = [row.get("identifier_assertions"), row.get("source_identifiers"), result.get("primary_identifiers"),
               result.get("source_comparison", {}).get("source_identifiers"), {"doi": row.get("doi")}]
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        for kind, values in bucket.items():
            if not isinstance(values, list):
                values = [values]
            for value in values:
                if not isinstance(value, (str, int)) or isinstance(value, bool):
                    continue
                text = str(value).strip()
                if kind.lower() == "doi":
                    text = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", unquote(text), flags=re.I).lower()
                    if re.fullmatch(r"10\.[0-9]{4,9}/\S+", text):
                        output["doi"].add(text)
                elif kind.lower() in {"pmcid", "pmc"}:
                    text = text.upper()
                    text = "PMC" + text if text.isdigit() else text
                    if re.fullmatch(r"PMC[1-9][0-9]*", text):
                        output["pmcid"].add(text)
                elif kind.lower() in {"arxiv", "arxivid"}:
                    if normalized := arxiv_base(text):
                        output["arxiv_base"].add(normalized)
    url = canonical_url(row.get("canonical_url") or row.get("final_url") or row.get("original_url"))
    if url:
        output["canonical_url"].add(url)
        if normalized := arxiv_base(url):
            output["arxiv_base"].add(normalized)
    for key in ["id", "work_id"]:
        if row.get(key):
            output[key].add(str(row[key]))
    for key, artifact in result.get("artifacts", {}).items():
        if key == "raw":
            output["raw_sha256"].add(artifact["sha256"])
    if result.get("observed_normalized_markdown_sha256") and result.get("characters", 0):
        output["normalized_markdown_sha256"].add(result["observed_normalized_markdown_sha256"])
    if result.get("output_markdown_sha256") and result.get("characters", 0):
        output["literal_utf8_markdown_sha256"].add(result["output_markdown_sha256"])
    if result.get("output_markdown_sha256") and isinstance(row.get("normalized_body_sha256"), str) and row["normalized_body_sha256"]:
        output["manifest_body_sha256"].add(row["normalized_body_sha256"])
    return output


def audit_manifest(manifest, *, root=ROOT, archive_db=None, expected_sha256=None):
    """Stream the exact manifest bytes; keep only compact per-row diagnostics."""
    script_hash_before = hash_file(Path(__file__))
    if expected_sha256 and hash_file(manifest) != expected_sha256:
        raise ValueError("Frozen manifest SHA256 does not match the supplied anchor.")
    results = []
    duplicate_maps = defaultdict(lambda: defaultdict(list))
    counters = {key: Counter() for key in ["status", "discipline", "channel", "family", "course", "scope", "role", "admission", "genre"]}
    manifest_hash = hashlib.sha256()
    connection = None
    archive_status = {"status": "not_requested", "separate_from_source_capture_integrity": True}
    if archive_db is not None:
        archive_status.update(path=str(archive_db), status="not_present")
        if archive_db.is_file():
            try:
                connection = sqlite3.connect("file:" + archive_db.resolve().as_posix() + "?mode=ro", uri=True, timeout=5)
                connection.execute("PRAGMA query_only=ON")
                connection.execute("BEGIN")
                connection.execute("SELECT 1 FROM archive_pages LIMIT 1").fetchone()
                archive_status["status"] = "readonly_transaction_snapshot"
            except sqlite3.Error as error:
                if connection is not None:
                    connection.close()
                connection = None
                archive_status.update(status="unavailable", error_type=type(error).__name__)
    eligible_count = 0
    manifest_bytes = 0
    malformed = 0
    expected_archive_ids = set()
    canonical_archive_seen = False
    try:
        with manifest.open("rb") as stream:
            for line_number, line in enumerate(stream, 1):
                manifest_hash.update(line)
                manifest_bytes += len(line)
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict):
                        raise ValueError
                except (ValueError, UnicodeDecodeError):
                    malformed += 1
                    results.append({"manifest_line": line_number, "id": None, "artifacts": {},
                                    "integrity_errors": ["manifest_row_invalid_json_object"], "review_signals": [],
                                    "provenance_gaps": [], "parser_revision": None})
                    continue
                try:
                    result = audit_row(row, root=root, archive=connection)
                except Exception as error:
                    # Never silently lose a manifest row because one diagnostic
                    # encounters a surprising source structure.
                    result = {"id": row.get("id"), "artifacts": {}, "integrity_errors": [],
                              "review_signals": ["row_audit_exception"], "provenance_gaps": [],
                              "parser_revision": row.get("parser_revision_sha256"),
                              "audit_error_type": type(error).__name__}
                result["manifest_line"] = line_number
                result["manifest_row_sha256"] = sha(line)
                if "retained_work_representative" in row:
                    canonical_archive_seen = True
                if archive_expected(row) is True:
                    expected_archive_ids.add(str(row.get("id")))
                for key in ["id", "status", "discipline", "source_channel", "source_family", "course", "content_role", "full_text_eligibility", "primary_source_genre", "parser_revision_sha256", "replay_parser_revision_sha256"]:
                    if row.get(key) is not None and not isinstance(row[key], str):
                        result["integrity_errors"].append("manifest_field_" + key + "_not_string")
                if not isinstance(result.get("parser_revision"), (str, type(None))):
                    result["parser_revision"] = None
                result["identity_values"] = {key: sorted(values) for key, values in identities(row, result).items()}
                for key in ["doi", "pmcid", "arxiv_base"]:
                    if len(result["identity_values"].get(key, [])) > 1:
                        result["review_signals"].append("conflicting_" + key + "_identity_assertions")
                for key, values in result["identity_values"].items():
                    for value in values:
                        duplicate_maps[key][value].append({"id": row.get("id"), "line": line_number,
                                                          "body_hash": result.get("observed_normalized_markdown_sha256"),
                                                          "literal_body_hash": result.get("output_markdown_sha256"),
                                                          "fulltext_eligible": row.get("fulltext_eligible") is True,
                                                          "retained_representative": row.get("retained_work_representative") is True,
                                                          "capture_revision": row.get("parser_revision_sha256"),
                                                          "output_revision": result.get("parser_revision")})
                results.append(result)
                counters["status"][counter_label(row.get("status"))] += 1
                counters["scope"]["baseline" if row.get("baseline") else "expansion"] += 1
                counters["role"][counter_label(row.get("content_role"))] += 1
                counters["admission"][counter_label(row.get("full_text_eligibility"))] += 1
                counters["genre"][counter_label(row.get("primary_source_genre"))] += 1
                if row.get("fulltext_eligible") is True:
                    eligible_count += 1
                    for key, field in [("discipline", "discipline"), ("channel", "source_channel"), ("family", "source_family")]:
                        counters[key][counter_label(row.get(field))] += 1
                    if row.get("course"):
                        counters["course"][counter_label(row["course"])] += 1
        if connection is not None and canonical_archive_seen:
            archive_ids = Counter()
            invalid_archive_rows = 0
            try:
                for url, capture_id in connection.execute("SELECT url,CASE WHEN json_valid(payload) THEN json_extract(payload,'$.capture_id') END FROM archive_pages"):
                    if isinstance(capture_id, str) and capture_id:
                        archive_ids[capture_id] += 1
                    else:
                        invalid_archive_rows += 1
                archive_status["retained_set_comparison"] = {
                    "expected_capture_count": len(expected_archive_ids), "actual_capture_count": len(archive_ids),
                    "actual_row_count": sum(archive_ids.values()) + invalid_archive_rows,
                    "missing_expected_capture_ids": compact_missing(sorted(expected_archive_ids - set(archive_ids))),
                    "unexpected_capture_ids": compact_missing(sorted(set(archive_ids) - expected_archive_ids)),
                    "multiple_rows_per_capture_id": compact_missing(sorted(key for key, value in archive_ids.items() if value > 1)),
                    "invalid_or_unidentified_payload_rows": invalid_archive_rows,
                }
            except sqlite3.Error as error:
                archive_status["retained_set_comparison"] = {"status": "query_failed", "error_type": type(error).__name__}
    finally:
        if connection is not None:
            connection.close()
    if canonical_archive_seen and "retained_set_comparison" not in archive_status:
        archive_status["retained_set_comparison"] = {"status": "not_checked_archive_unavailable",
                                                     "expected_capture_count": len(expected_archive_ids)}
    duplicate_candidates = {}
    for kind, values in duplicate_maps.items():
        duplicate_candidates[kind] = [
            {"value": value, "rows": members, "distinct_observed_body_hashes": len({m["body_hash"] for m in members if m["body_hash"]}),
             "distinct_literal_body_hashes": len({m["literal_body_hash"] for m in members if m["literal_body_hash"]}),
             "classification": "lossy_NFKC_whitespace_match_not_identity" if kind == "normalized_markdown_sha256" else "declared_hash_candidate_algorithm_dependent_not_identity" if kind == "manifest_body_sha256" else "exact_UTF8_text_match_not_work_identity_certification" if kind == "literal_utf8_markdown_sha256" else "identity_or_version_candidate_no_automatic_merge"}
            for value, members in values.items() if len(members) > 1
        ]
    original_digest = manifest_hash.hexdigest()
    final_digest = hash_file(manifest)
    report = {
        "schema_version": "expansion-independent-corpus-audit-3.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "snapshot": manifest.as_posix(), "snapshot_sha256": original_digest,
        "manifest": {"path": manifest.as_posix(), "sha256": original_digest, "bytes": manifest_bytes,
                     "expected_sha256": expected_sha256,
                     "sha256_after_audit": final_digest, "unchanged_during_audit": original_digest == final_digest,
                     "nonblank_rows_covered": len(results), "malformed_rows": malformed},
        "diagnostic_script_sha256": script_hash_before,
        "diagnostic_script_unchanged_during_audit": script_hash_before == hash_file(Path(__file__)),
        "scope": "All nonblank rows of the explicitly supplied finite manifest only. Capture/replay revisions are separate. Baseline425 and original707 are not implied by a new-expansion snapshot; omitted scopes are neither audited nor failed. Collector eligibility is provisional, not model-certified.",
        "summary": {
            "rows": len(results), "status_counts": dict(counters["status"]), "scope_counts": dict(counters["scope"]),
            "collector_eligible_rows": eligible_count, "content_role_counts": dict(counters["role"]),
            "admission_state_counts": dict(counters["admission"]), "genre_counts": dict(counters["genre"]),
            "eligible_by_discipline": dict(counters["discipline"]), "eligible_by_channel": dict(counters["channel"]),
            "rows_with_integrity_errors": sum(bool(row["integrity_errors"]) for row in results),
            "rows_with_review_signals": sum(bool(row["review_signals"]) for row in results),
            "artifact_hashes_checked": sum(len(row["artifacts"]) for row in results),
            "review_signal_counts": dict(Counter(signal for row in results for signal in row["review_signals"])),
            "parser_revision_counts": dict(Counter(row["parser_revision"] for row in results)),
            "provenance_gap_counts": dict(Counter(gap for row in results for gap in row["provenance_gaps"])),
            "source_comparison_status_counts": dict(Counter(row.get("source_comparison", {}).get("status", "not_applicable_or_no_raw") for row in results)),
            "archive_comparison_counts": dict(Counter(row.get("archive_roundtrip", {}).get("status", "not_checked") for row in results)),
            "deterministic_errors": sum("row_audit_exception" in row["review_signals"] for row in results),
            "jats_raw_primary_body_rows": sum(row.get("source_comparison", {}).get("primary_body_present") is True for row in results),
            "eligible_jats_raw_primary_body_rows": sum(row.get("collector_fulltext_eligible") is True and row.get("source_comparison", {}).get("primary_body_present") is True for row in results),
            "eligible_rows_with_integrity_errors": sum(row.get("collector_fulltext_eligible") is True and bool(row["integrity_errors"]) for row in results),
            "literal_hash_checks": sum(row.get("literal_identity_check", {}).get("matches") is not None for row in results),
            "literal_hash_mismatch_rows": sum(row.get("literal_identity_check", {}).get("matches") is False for row in results),
            "retained_representative_rows": sum(row.get("retained_work_representative") is True for row in results),
            "intentionally_rejected_without_outputs": sum(row.get("output_state") == "replay_rejected_no_output_expected" for row in results),
            "documented_historical_first_event_loss_rows": sum(row.get("historical_artifact_checks", {}).get("original_parser_bytes", {}).get("known_loss_is_historical") is True for row in results),
            "historical_artifacts_changed_since_replay": sum(check.get("matches_replay_observation") is False for row in results for check in row.get("historical_artifact_checks", {}).values()),
            "historical_artifacts_unavailable_for_recheck": sum(check.get("status") in {"unreadable", "outside_workspace", "invalid_history_shape"} for row in results for check in row.get("historical_artifact_checks", {}).values()),
            "expected_retained_archive_rows": len(expected_archive_ids),
        },
        "counting_cautions": {
            "certified_unique_main_text_work_count": None,
            "global_target": 7000, "discipline_target": 875,
            "family_target_cap": 1400, "single_course_target_cap": 40,
            "source_family_taxonomy_verified": False,
            "provisional_family_counts": dict(counters["family"]),
            "provisional_course_counts": dict(counters["course"]),
            "families_above_absolute_target_cap": [key for key, value in counters["family"].items() if value > 1400],
            "courses_above_target_cap": [key for key, value in counters["course"].items() if value > 40],
            "note": "Absence of cap violations in a partial snapshot does not demonstrate achieved diversity. Hosts/providers are not interchangeable with publisher families. Empty work_id does not prove uniqueness; source/body hash matches are duplicate candidates rather than identity adjudication.",
        },
        "duplicate_candidates": duplicate_candidates,
        "literal_identity_diagnostics": {
            "normalization_policy": "Exact UTF-8 bytes only for literal identity. Unicode normalization, whitespace collapse and case folding are never literal duplicate proof.",
            "exact_text_match_groups": duplicate_candidates.get("literal_utf8_markdown_sha256", []),
            "lossy_NFKC_collision_groups": [group for group in duplicate_candidates.get("normalized_markdown_sha256", []) if group["distinct_literal_body_hashes"] > 1],
            "automatic_merge_performed": False,
        },
        "archive_scope": archive_status,
        "rows": results,
        "limits": [
            "No network calls, production re-extraction, image interpretation, scientific validation or source-file modifications. Raw XML/DOM traversal and bounded PDF page-tree inspection only.",
            "All-row deterministic checks do not mean all-row model semantic review.",
            "Unicode signals are not automatic corruption verdicts; zero signals do not prove equation, table, prose or image fidelity.",
            "Source-template completeness and MAIN TEXT eligibility require the separate discipline reviews and final replay/admission decisions.",
            "Source parser budget is 12 MiB per artifact; all artifact bytes are still hashed in streaming chunks. XML declarations never load external DTDs or resolve entities. Source detail lists are capped at40 while total counts remain explicit.",
        ],
    }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, help="Frozen finite JSONL manifest; no live inventory discovery.")
    parser.add_argument("--manifest-sha256", help="Expected frozen manifest SHA256 supplied by its owner.")
    parser.add_argument("--output", type=Path, help="New JSON file under docs/research/expansion/audits; never overwrite prior evidence.")
    parser.add_argument("--archive-db", type=Path, default=ROOT / "data/research-expansion/archive.db")
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = (args.output or AUDITS / f"audit-{stamp}.json").resolve()
    if output.suffix != ".json" or not output.is_relative_to(AUDITS.resolve()):
        parser.error("--output must be a .json file under docs/research/expansion/audits.")
    if output.exists():
        parser.error("Refusing to overwrite existing audit evidence; choose a new output path.")
    if args.manifest.name == "current-inventory.jsonl":
        parser.error("Freeze current-inventory first; --manifest must refer to a finite snapshot.")
    try:
        completion = completion_anchor(args.manifest.resolve())
        expected = args.manifest_sha256 or (completion.get("manifest_sha256") if completion else None)
        if expected is not None and not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("Expected manifest SHA256 must be 64 lowercase hexadecimal characters.")
        report = audit_manifest(args.manifest.resolve(), archive_db=args.archive_db, expected_sha256=expected)
        report["replay_completion_anchor"] = completion
    except (OSError, ValueError) as error:
        parser.error(str(error))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({"path": str(output), "sha256": hash_file(output), "manifest_sha256": report["snapshot_sha256"],
                      "summary": report["summary"]}, ensure_ascii=True))


def completion_anchor(manifest):
    """A replay manifest is audit-ready only after its matching summary exists."""
    if manifest.name != "manifest.jsonl" or not (manifest.parent / "run-inputs.json").is_file():
        return None
    summary = manifest.parent / "summary.json"
    if not summary.is_file():
        raise ValueError("Replay summary.json is absent; refusing to audit live partial outputs.")
    if summary.stat().st_size > MAX_PARSE_BYTES:
        raise ValueError("Replay summary is above the audit input budget.")
    data = json.loads(summary.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("manifest_sha256") != hash_file(manifest):
        raise ValueError("Replay completion summary does not anchor this manifest SHA256.")
    return {"path": str(summary), "sha256": hash_file(summary), "manifest_sha256": data["manifest_sha256"],
            "rows": data.get("rows")}


if __name__ == "__main__":
    main()
