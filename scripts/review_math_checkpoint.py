"""Read-only, fixed-checkpoint mathematics diagnostics; no network or import."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sqlite3

from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data/research-expansion/replays/canonical-checkpoint-20261130T123410Z-v2/manifest.jsonl"
EXPECTED = "940cb145546fc528155e2c927d2d6187d448526e6899b037e7026496f8d329fd"
OUTPUT = ROOT / "docs/research/expansion/reviews/mathematics-checkpoint-diagnostics.json"
spec = importlib.util.spec_from_file_location("math_prior_diagnostics", ROOT / "scripts/review_math.py")
prior = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def resolve(value):
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def main():
    manifest_bytes = MANIFEST.read_bytes()
    assert sha(manifest_bytes) == EXPECTED
    corpus = [json.loads(line) for line in manifest_bytes.decode("utf-8").splitlines() if line]
    owned = [row for row in corpus if row.get("discipline") == "mathematics"
             or row.get("reviewed_primary_discipline") == "mathematics"]
    db = MANIFEST.parent / "reviewed-archive.sqlite"
    connection = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    stored = {url: (body, json.loads(payload), stamp) for url, body, payload, stamp in
              connection.execute("SELECT url,markdown,payload,fetched_at FROM archive_pages")}
    diagnostics = []
    try:
        for row in owned:
            out = {key: row.get(key) for key in (
                "id", "status", "fulltext_eligible", "retained_work_representative", "title", "doi",
                "engine", "source_family", "original_url", "raw_path", "raw_sha256", "page_path",
                "page_sha256", "text_path", "text_sha256", "exclusion_reason", "error", "pending_identity_review")}
            out["artifact_hash_checks"] = {}
            for kind in ("raw", "page", "text"):
                value, expected = row.get(kind + "_path"), row.get(kind + "_sha256")
                if not value:
                    status = "not_recorded"
                elif not resolve(value).is_file():
                    status = "missing"
                else:
                    actual = sha(resolve(value).read_bytes())
                    status = "verified" if actual == expected else "mismatch_or_unanchored"
                out["artifact_hash_checks"][kind] = status
            if row.get("status") != "success" or not row.get("page_path"):
                diagnostics.append(out)
                continue
            page = json.loads(resolve(row["page_path"]).read_text(encoding="utf-8"))
            body = page["markdown"]
            out.update(actual_engine=page.get("engine"), characters=len(body),
                       non_whitespace_characters=len(re.sub(r"\s+", "", body)),
                       replacement_characters=body.count("\ufffd"),
                       control_characters=sum(ord(c) < 32 and c not in "\r\n\t" for c in body),
                       warnings=page.get("warnings", []), quality=page.get("quality"),
                       body_prefix=body[:220],
                       literal_text_hash_match=sha(body.encode("utf-8")) == row["text_sha256"],
                       capture_identity_match=page.get("capture_id") == row["id"] and page.get("raw_sha256") == row["raw_sha256"])
            glyph_runs = re.findall(r"(?:/[A-Z][A-Z0-9]{1,3}){3,}", body)
            out["pdf_glyph_name_run_count"] = len(glyph_runs)
            out["pdf_glyph_name_characters"] = sum(map(len, glyph_runs))
            out["pdf_glyph_name_character_ratio"] = round(sum(map(len, glyph_runs)) / max(len(body), 1), 5)
            out["references_first_output"] = bool(re.match(r"\s*#{1,6}\s+References\b", body, re.I))
            raw_path = resolve(row["raw_path"])
            if page.get("engine") in {"pypdf", "pdf_layout"}:
                raw = raw_path.read_bytes()
                try:
                    physical_count = len(PdfReader(raw_path).pages)
                    markers = [int(x) for x in re.findall(r"^## Page (\d+)\s*$", body, re.M)]
                    out["pdf"] = {"physical_page_count": physical_count,
                                  "declared_page_count": page.get("page_count"),
                                  "marker_count": len(markers),
                                  "missing_page_markers": sorted(set(range(1, physical_count + 1)) - set(markers)),
                                  "duplicate_page_markers": [x for x, n in Counter(markers).items() if n > 1],
                                  "extra_page_markers": sorted(set(markers) - set(range(1, physical_count + 1))),
                                  "symbol_set_encoding_literal_in_raw": b"/SymbolSetEncoding" in raw,
                                  "visual_review": "not_performed_by_diagnostic"}
                except Exception as error:
                    out["pdf_diagnostic_error"] = f"{type(error).__name__}: {error}"
            else:
                raw = raw_path.read_bytes()
                soup = BeautifulSoup(raw, "lxml")
                out["raw_headings"] = [x.get_text(" ", strip=True) for x in soup.select("h1,h2,h3,h4,h5,h6")]
                boxes = soup.select(".article-box")
                sections = []
                for box in boxes:
                    heading = box.select_one(".article-con-title")
                    if heading:
                        sections.append({"heading": heading.get_text(" ", strip=True),
                                         "text_characters": len(box.get_text(" ", strip=True))})
                out["koreascience_article_sections"] = sections
                out["koreascience_landing_template"] = bool(sections and any(x["heading"] == "Abstract" for x in sections))
                out["separate_pdf_links"] = [x.get("href") for x in soup.select("a[href]")
                                             if re.search(r"\.pdf(?:$|[?#])", x.get("href", ""), re.I)]
                if "mit-ocw" in page.get("engine", ""):
                    source = prior.html_source(raw, row["original_url"])
                    out["mit_content_compare"] = prior.html_compare(source, page)
            archived = stored.get(page["url"])
            out["archive"] = {"url_present": archived is not None,
                              "stored_capture_id": archived[1].get("capture_id") if archived else None,
                              "this_capture_present": bool(archived and archived[1].get("capture_id") == row["id"])}
            if row.get("retained_work_representative"):
                out["archive"]["body_matches"] = bool(archived and archived[0] == body)
                fts = connection.execute("SELECT title,markdown FROM archive_fts WHERE url=?", (page["url"],)).fetchall()
                out["archive"]["fts_rows"] = len(fts)
                out["archive"]["fts_body_matches"] = len(fts) == 1 and fts[0][1] == body
                tokens = re.findall(r"[A-Za-z]{7,}", body)
                token = next((x for x in tokens if x.lower() not in {"https", "references", "copyright"}), None)
                if token:
                    out["archive"]["fts_probe"] = token
                    out["archive"]["fts_probe_match"] = bool(connection.execute(
                        "SELECT 1 FROM archive_fts WHERE archive_fts MATCH ? AND url=?", ('"' + token + '"', page["url"])).fetchone())
            diagnostics.append(out)
    finally:
        connection.close()
    summary = {
        "manifest_path": str(MANIFEST.relative_to(ROOT)).replace("\\", "/"),
        "manifest_sha256": EXPECTED, "corpus_row_count": len(corpus), "deterministic_owned_row_count": len(owned),
        "ownership_rule": "discipline or reviewed_primary_discipline equals mathematics",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status_counts": dict(Counter(r["status"] for r in diagnostics)),
        "success_engine_counts": dict(Counter(r["actual_engine"] for r in diagnostics if "actual_engine" in r)),
        "eligible_count": sum(r["fulltext_eligible"] is True for r in diagnostics),
        "promotable_count": sum(r["retained_work_representative"] is True for r in diagnostics),
        "references_first_ids": [r["id"] for r in diagnostics if r.get("references_first_output")],
        "koreascience_landing_ids": [r["id"] for r in diagnostics if r.get("koreascience_landing_template")],
        "high_glyph_name_ratio_ids": [r["id"] for r in diagnostics if r.get("pdf_glyph_name_character_ratio", 0) > .1],
        "physical_pdf_pages_diagnosed": sum(r.get("pdf", {}).get("physical_page_count", 0) for r in diagnostics),
        "no_network": True, "main_archive_modified": False, "frozen_inputs_modified": False,
        "semantic_or_visual_pass_inferred": False, "rows": diagnostics,
    }
    OUTPUT.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items() if key != "rows"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
