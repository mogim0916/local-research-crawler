"""Read-only diagnostics for the frozen psychology canonical checkpoint.

This script does not re-extract, fetch, classify scientific truth, or write a DB.
The separate reviewer report records manual judgments and sampling limits.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from lxml import etree
from lxml import html as lhtml
from markdown_it import MarkdownIt

from local_crawler.archive import Archive


MANIFEST = Path("data/research-expansion/replays/canonical-checkpoint-20261130T123410Z-v2/manifest.jsonl")
EXPECTED_SHA = "940cb145546fc528155e2c927d2d6187d448526e6899b037e7026496f8d329fd"
OUTPUT = Path("docs/research/expansion/reviews/psychology-checkpoint-diagnostics.json")
SELECTED = [
    ("exp-19fd67affcfd8f34adb4", "prior_fix_openstax_outline_and_figure"),
    ("exp-6f669a5f8cb6236db429", "prior_fix_openstax_podcast_and_figures"),
    ("exp-fe858ad803a2db1e47cc", "novel_case_report_cureus"),
    ("exp-e001afa0941ac1e7fbf7", "novel_randomized_trial_jmir"),
    ("exp-b1e85cd3dce01042fe09", "novel_computational_model_nature_jats"),
    ("exp-94fc7a901fe11871cb51", "deterministic_random_accepted"),
    ("exp-598840da6748ddb5d8a3", "excluded_correction_notice"),
]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def norm(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value or "")).strip()


def words(value):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFC", value).casefold()))


def text(node):
    return norm("".join(node.itertext())) if node is not None else ""


def source_article(raw):
    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True))
    return root if root.tag == "article" else root.find("article")


def visible_markdown(markdown):
    rendered = MarkdownIt("commonmark", {"html": True}).render(markdown)
    root = lhtml.fragment_fromstring(rendered, create_parent="div")
    # Source XML intentionally displayed in fences is not lost text. Strip only
    # recognizable XML tags after HTML text extraction, not mathematical '<'.
    value = html.unescape(" ".join(root.itertext()))
    value = re.sub(r"</?[A-Za-z][\w:.-]*(?:\s[^<>]*?)?/?>", " ", value)
    return words(value), root


def jats_diagnostic(raw, page):
    article = source_article(raw)
    front = article.find("front/article-meta")
    source_id_records = [{"type": n.get("pub-id-type"), "value": text(n)} for n in front.findall("article-id")]
    ids = {}
    for record in source_id_records:
        ids.setdefault(record["type"], record["value"])
    output_ids = page.get("identifiers", {})
    id_checks = {k: output_ids.get(k) == v for k, v in ids.items()}
    if "pmc" in ids and "pmc" not in output_ids:
        id_checks["pmc"] = output_ids.get("pmcid") == "PMC" + ids["pmc"].removeprefix("PMC")
    author_components = []
    for c in front.findall("contrib-group/contrib"):
        if c.get("contrib-type") not in (None, "author"):
            continue
        name = c.find("name")
        if name is not None:
            author_components.append([text(name.find("given-names")), text(name.find("surname"))])
        elif c.find("collab") is not None:
            author_components.append([text(c.find("collab"))])
    authors = page.get("authors", [])
    ordered_author_components = len(authors) == len(author_components) and all(
        all(words(component) in words(output) for component in components if component)
        for components, output in zip(author_components, authors)
    )
    refs = article.findall("./back/.//ref")
    raw_ref_ids = [n.get("id") for n in refs]
    output_ref_ids = [r.get("id") for r in page.get("references", [])]
    body = article.find("body")
    visible, rendered = visible_markdown(page["markdown"])
    serialized_page = words(json.dumps(page, ensure_ascii=False))
    long_nodes, absent = 0, []
    # Independent leaf text-node presence is an omission signal, not paragraph
    # order, punctuation, mathematical meaning, or figure-pixel verification.
    if body is not None:
        for node in body.xpath(".//text()[normalize-space()]"):
            parent = node.getparent()
            if any(etree.QName(a).localname in {"math", "tex-math"} for a in [parent, *parent.iterancestors()]):
                continue
            value = norm(str(node))
            if len(value) < 80:
                continue
            long_nodes += 1
            if words(value) not in visible:
                absent.append({"xpath": parent.getroottree().getpath(parent), "prefix": value[:140],
                               "whole_node_present_in_any_serialized_page_field": words(value) in serialized_page})
    return {
        "article_type": article.get("article-type"),
        "primary_article_ids": ids,
        "source_article_id_records": source_id_records,
        "all_source_article_id_records_retained": all(record in page.get("article_ids", []) for record in source_id_records),
        "primary_identity_checks": id_checks,
        "title_matches_primary_front": norm(page.get("title")) == text(front.find("title-group/article-title")),
        "author_order_components_match_primary_front": ordered_author_components,
        "source_author_count": len(author_components), "saved_author_count": len(authors),
        "source_body_present": body is not None,
        "source_body_long_leaf_text_nodes": long_nodes,
        "missing_long_leaf_text_node_signals": absent,
        "raw_reference_count": len(refs), "saved_reference_count": page.get("reference_count"),
        "reference_ids_and_order_match": raw_ref_ids == output_ref_ids,
        "source_table_count": len(article.xpath("./body//table-wrap | ./floats-group//table-wrap")),
        "saved_table_count": page.get("table_count"),
        "source_body_xref_count": len(body.findall(".//xref")) if body is not None else 0,
        "rendered_blockquotes": len(rendered.findall(".//blockquote")),
        "all_structure_and_math_meaning_verified": False,
    }


class ReadOnlyArchive(Archive):
    def __init__(self, path):
        self.path = Path(path).resolve()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        try:
            yield connection
        finally:
            connection.close()


def main():
    assert sha(MANIFEST) == EXPECTED_SHA
    all_rows = [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines()]
    rows = [r for r in all_rows if r.get("discipline") == "psychology"]
    db = MANIFEST.parent / "reviewed-archive.sqlite"
    archive = ReadOnlyArchive(db)
    diagnostics = []
    with archive._connect() as connection:
        for row in rows:
            d = {
                "id": row["id"], "status": row["status"], "type": row.get("document_type"),
                "raw_path": row.get("raw_path"), "raw_sha256": row.get("raw_sha256"),
                "page_path": row.get("page_path"), "page_sha256": row.get("page_sha256"),
                "text_path": row.get("text_path"), "text_sha256": row.get("text_sha256"),
                "discovery_discipline": row["discipline"],
                "query_id": row.get("query_id"), "title": row.get("title"),
                "fulltext_eligible": row.get("fulltext_eligible"),
                "retained_work_representative": row.get("retained_work_representative"),
                "admission_reason": row.get("admission_reason"),
                "exclusion_reason": row.get("exclusion_reason"),
                "historical_lineage_present": bool(row.get("original_extraction_lineage")),
                "hash_checks": {}, "errors": [],
            }
            for kind in ("raw", "page", "text"):
                path = row.get(kind + "_path")
                if path:
                    d["hash_checks"][kind] = sha(path) == row.get(kind + "_sha256")
            if row.get("page_path"):
                page = json.loads(Path(row["page_path"]).read_text(encoding="utf-8"))
                markdown = page["markdown"]
                d.update({
                    "markdown_exact_text_file": Path(row["text_path"]).read_bytes() == markdown.encode("utf-8"),
                    "capture_id_matches": page.get("capture_id") == row["id"],
                    "source_raw_hash_matches": page.get("raw_sha256") == row.get("raw_sha256"),
                    "manifest_title_matches": row.get("title") == page["title"],
                    "manifest_authors_match": row.get("authors") == page.get("authors", []),
                    "chars_match": row.get("chars") == len(markdown),
                    "replacement_characters": markdown.count("\ufffd"),
                    "c0_controls": sum(ord(c) < 32 and c not in "\n\r\t" for c in markdown),
                    "declared_truncation_fields": [k for k, v in page.items() if k.endswith("_truncated") and v],
                    "runtime_source_reviewed": page.get("quality", {}).get("source_reviewed"),
                    "runtime_model_reviewed": page.get("quality", {}).get("model_reviewed"),
                    "engine": page.get("engine"),
                })
                stored = connection.execute("SELECT payload FROM archive_pages WHERE url=?", (page["url"],)).fetchone()
                fts = connection.execute("SELECT title,markdown FROM archive_fts WHERE url=?", (page["url"],)).fetchone()
                d["staging_present"] = stored is not None
                expected = row.get("fulltext_eligible") is True and row.get("retained_work_representative") is True
                d["staging_presence_matches_admission"] = d["staging_present"] == expected
                if stored:
                    payload = json.loads(stored["payload"])
                    d["staging_payload_exact_page"] = payload == page
                    d["staging_text_exact_page"] = payload.get("markdown") == markdown
                    d["fts_title_and_text_exact"] = bool(fts) and fts["title"] == page["title"] and fts["markdown"] == markdown
                if row.get("document_type") == "jats_xml":
                    d["jats"] = jats_diagnostic(Path(row["raw_path"]).read_bytes(), page)
            diagnostics.append(d)
    accepted = sorted([r for r in rows if r.get("fulltext_eligible") and r.get("retained_work_representative")], key=lambda r: r["id"])
    seed = EXPECTED_SHA + ":psychology-checkpoint-random-v1"
    index = int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(accepted)
    assert accepted[index]["id"] == "exp-94fc7a901fe11871cb51"
    samples = []
    for sample_id, reason in SELECTED:
        row = next(r for r in rows if r["id"] == sample_id)
        page = json.loads(Path(row["page_path"]).read_text(encoding="utf-8"))
        query = " ".join(re.findall(r"[^\W_]+", page["title"], re.UNICODE)[:10])
        results = archive.search(query, limit=50)
        got = archive.get(page["url"], ttl_seconds=10**12)
        samples.append({
            "id": sample_id, "reason": reason, "query": query,
            "actual_readonly_archive_get_found": got is not None,
            "get_markdown_exact": got is not None and got["markdown"] == page["markdown"],
            "get_primary_identifiers_exact": got is not None and got.get("identifiers") == page.get("identifiers"),
            "actual_readonly_archive_search_results": len(results),
            "search_returns_own_url": any(r["url"] == page["url"] for r in results),
            "expected_retained": row.get("fulltext_eligible") is True and row.get("retained_work_representative") is True,
        })
    summary = {
        "owned_rows": len(rows), "parse_success": sum(r["status"] == "success" for r in rows),
        "parse_failure": sum(r["status"] != "success" for r in rows),
        "structurally_eligible_and_retained": len(accepted),
        "hashes_checked": sum(len(r["hash_checks"]) for r in diagnostics),
        "hash_failures": sum(not v for r in diagnostics for v in r["hash_checks"].values()),
        "jats_rows": sum("jats" in r for r in diagnostics),
        "jats_primary_id_mismatches": sum(not v for r in diagnostics for v in r.get("jats", {}).get("primary_identity_checks", {}).values()),
        "jats_title_mismatches": sum(not r["jats"]["title_matches_primary_front"] for r in diagnostics if "jats" in r),
        "jats_author_component_mismatch_rows": sum(not r["jats"]["author_order_components_match_primary_front"] for r in diagnostics if "jats" in r),
        "jats_reference_order_mismatch_rows": sum(not r["jats"]["reference_ids_and_order_match"] for r in diagnostics if "jats" in r),
        "jats_long_leaf_text_nodes": sum(r.get("jats", {}).get("source_body_long_leaf_text_nodes", 0) for r in diagnostics),
        "jats_missing_long_leaf_text_signals": sum(len(r.get("jats", {}).get("missing_long_leaf_text_node_signals", [])) for r in diagnostics),
        "staging_presence_mismatch_rows": sum(not r.get("staging_presence_matches_admission", True) for r in diagnostics),
        "staging_payload_mismatch_rows": sum(not r.get("staging_payload_exact_page", True) for r in diagnostics),
        "fts_mismatch_rows": sum(not r.get("fts_title_and_text_exact", True) for r in diagnostics),
        "engine_counts": dict(Counter(r.get("engine") for r in diagnostics)),
    }
    report = {
        "schema_version": "psychology-checkpoint-diagnostics-1.1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "manifest": MANIFEST.as_posix(), "manifest_sha256": EXPECTED_SHA,
        "checkpoint_not_7000_completion": True, "staging_database": db.as_posix(),
        "production_writes": 0, "network_requests": 0,
        "database_access": "SQLite URI mode=ro plus query_only; actual Archive.get/search inherited using read-only connection override; no Archive initialization DDL.",
        "scope": "Discovery-labelled psychology rows, not a certified psychology quota or source-family diversity count.",
        "summary": summary, "random_draw": {"seed": seed, "sorted_population": len(accepted), "zero_based_index": index, "id": accepted[index]["id"]},
        "sample_retrieval_checks": samples, "rows": diagnostics,
        "limits": ["No pixel inspection or PDF visual re-review in this diagnostic run.", "Identity/text-node presence and FTS integrity do not validate statistics, causality, equations, study quality, or complete source meaning.", "Candidate node signals require manual adjudication; not all signals are extraction defects.", "Novel samples are three JATS publisher/research-design variants, not three newly acquired file formats."],
    }
    assert sha(MANIFEST) == EXPECTED_SHA
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
