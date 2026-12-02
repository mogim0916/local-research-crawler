"""Offline computer-science diagnostics; no network or production parser imports.

Checks every CS manifest row against captured bytes. Signals are not semantic
certification. Manual review evidence in the report is retained between runs.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import ast
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote

from lxml import html
from pypdf import PdfReader
from trafilatura.utils import decode_file

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/research/reviews/computer_science.json"


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def url_key(url, base=""):
    p = urlsplit(urljoin(base, url))
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), unquote(p.path), p.query, p.fragment))


def normalized(value):
    return " ".join(value.split())


def expression_present(value, text):
    return bool(re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text))


def relevant(row):
    if row.get("discipline") in {"computer_science", "programming", "artificial_intelligence"}:
        return True
    text = (row["id"] + " " + row["original_url"]).lower()
    return any(x in text for x in ("cs229", "aimlcs", "mit-python", "arxiv-attention", "python.org", "cs106", "pytorch", "numpy"))


def scope_for(root, url):
    host = urlsplit(url).hostname
    if host == "ocw.mit.edu":
        for name in ("course-content-section", "expanded-description", "course-description"):
            nodes = root.xpath(f'//*[@id="{name}"]')
            if nodes:
                return nodes, "mit:#" + name
    if host == "see.stanford.edu" and "/course/" in url.lower():
        nodes = root.xpath('//*[@id="course-details" or @id="course-sessions"] | //div[contains(concat(" ",normalize-space(@class)," ")," video-player ")]')
        if nodes:
            return nodes, "see:video-player+course-details+course-sessions"
    if host == "cs229.stanford.edu":
        nodes = root.xpath('//*[@id="info"]')
        if nodes:
            return nodes, "cs229:#info"
    if host == "arxiv.org" and "/abs/" in url:
        nodes = root.xpath('//*[@id="abs"]') or root.xpath('//blockquote[contains(@class,"abstract")]')
        if nodes:
            return nodes, "arxiv:abstract"
    for xp in ("//article", "//main", "//body"):
        nodes = root.xpath(xp)
        if nodes:
            return nodes[:1], "generic:" + xp
    return [root], "generic:document"


def check_page(row, raw, page):
    markdown = page.get("markdown", "")
    r = {
        "engine": page.get("engine"), "markdown_chars": len(markdown),
        "markdown_sha256": hashlib.sha256(markdown.encode()).hexdigest(),
        "title": page.get("title"),
        "title_provenance": page.get("title_provenance"),
        "author_provenance": page.get("author_provenance"),
        "date_provenance": page.get("date_provenance"),
        "encoding": page.get("encoding"),
        "authors": page.get("authors"), "published_at": page.get("published_at"),
        "warnings": page.get("warnings", []), "quality": page.get("quality"),
        "replacement_characters": markdown.count("\ufffd"),
        "private_use_characters": sum(0xE000 <= ord(c) <= 0xF8FF for c in markdown),
        "non_whitespace_controls": sum(ord(c) < 32 and c not in "\t\r\n" for c in markdown),
        "protected_tokens_remaining": len(re.findall(r"LOCALCRAWLERPROTECTED\d+TOKEN", markdown)),
    }
    if raw.startswith(b"%PDF-"):
        r["kind"] = "pdf"
        r["visual_semantic_review_required"] = True
        return r
    if ".txt" == Path(row.get("raw_path", "")).suffix or row.get("content_type", "").startswith("text/plain"):
        source = raw.decode("utf-8-sig")
        r.update(kind="plain_code_or_text", raw_text_equal=source == markdown,
                 raw_text_preserved_in_fence=source.rstrip("\r\n") in markdown,
                 source_line_count=len(source.splitlines()))
        return r
    root = html.document_fromstring(decode_file(raw), parser=html.HTMLParser(no_network=True, recover=True, remove_comments=True))
    scope, label = scope_for(root, row.get("final_url", row["original_url"]))
    pre = [n for region in scope for n in region.xpath(".//pre")]
    source_codes = [n.text_content().replace("\r\n", "\n").rstrip("\n") for n in pre]
    md = markdown.replace("\r\n", "\n")
    r.update(kind="html", source_scope=label,
             source_pre_blocks=len(source_codes),
             code_blocks_exactly_present=sum(c in md for c in source_codes),
             code_blocks_missing=[{"index": i, "source": c[:1600]} for i, c in enumerate(source_codes) if c not in md],
             source_replacement_characters=decode_file(raw).count("\ufffd"))
    inline = list(dict.fromkeys(n.text_content() for region in scope for n in region.xpath(".//code[not(ancestor::pre)]") if n.text_content().strip()))
    md_unescaped = re.sub(r"\\([_*`\[\]{}])", r"\1", md)
    r["inline_code_total"] = len(inline)
    r["inline_code_missing"] = [c for c in inline if not expression_present(c, md_unescaped)][:60]
    r["source_code_hashes"] = [hashlib.sha256(c.encode()).hexdigest() for c in source_codes]
    if "programming-in-python" in row["original_url"]:
        syntax = []
        for index, code in enumerate(source_codes):
            try:
                ast.parse(code)
                syntax.append({"index": index, "parseable": True})
            except SyntaxError as exc:
                syntax.append({"index": index, "parseable": False, "line": exc.lineno, "reason": exc.msg,
                               "classification": "source snippet; may be intentional exercise"})
        r["source_python_syntax"] = syntax
    choices = []
    for region in scope:
        for node in region.xpath('.//div[contains(concat(" ",normalize-space(@class)," ")," multiple-choice-div ")]/label'):
            text = normalized(" ".join(node.xpath("text()")))
            correctness = "correct" if node.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," correctness-icon-correct ")]') else "incorrect"
            choices.append({"text": text, "correctness": correctness, "present": expression_present(text, md_unescaped)})
    r["quiz_choices"] = choices
    public_urls = {url_key(x["url"]) for x in page.get("resources", []) if isinstance(x, dict) and x.get("url")}
    media = []
    for region in scope:
        for node in region.xpath('.//iframe[@src]|.//video[@src]|.//source[@src]|.//track[@src]'):
            value = url_key(node.get("src"), row.get("final_url", row["original_url"]))
            media.append({"tag": node.tag, "url": value, "publicly_present": value in md_unescaped or value in public_urls})
    r["embedded_media"] = media
    if urlsplit(row["original_url"]).hostname == "see.stanford.edu":
        players = root.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," video-player ")]')
        titles = [normalized(n.text_content()) for player in players for n in player.xpath('.//h2')]
        r["selected_video_titles"] = [{"title": t, "present": t in normalized(md_unescaped)} for t in titles]
        bookmarks = [normalized(n.text_content()) for player in players for n in player.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," video-player-bookmark-notes ")]')]
        times = list(dict.fromkeys(re.findall(r"\b\d\d:\d\d:\d\d\b", " ".join(n.text_content() for n in players))))
        durations = [normalized(n.text_content()) for player in players for n in player.xpath('.//*[contains(concat(" ",normalize-space(@class)," ")," video-player-info-duration ")]')]
        r["selected_video_navigation"] = {
            "bookmarks": len(bookmarks), "bookmark_texts_missing": [x for x in bookmarks if x not in normalized(md_unescaped)],
            "timestamps": len(times), "timestamps_missing": [x for x in times if x not in md],
            "durations": durations, "durations_missing": [x for x in durations if x not in normalized(md_unescaped)],
            "interactive_seek_executed": False,
        }
    source_links = []
    for region in scope:
        for anchor in region.xpath('.//a[@href]'):
            href = anchor.get("href", "")
            if href.startswith(("#", "javascript:", "mailto:")):
                continue
            absolute = url_key(href, row.get("final_url", row["original_url"]))
            if not absolute.startswith(("https://", "http://")):
                continue
            if absolute not in [x["url"] for x in source_links]:
                source_links.append({"url": absolute, "label": normalized(anchor.text_content()),
                                     "in_markdown": absolute in md_unescaped,
                                     "in_resources": absolute in public_urls})
    r["source_link_count"] = len(source_links)
    r["links_missing_from_markdown"] = [x for x in source_links if not x["in_markdown"]]
    r["links_missing_from_public_output"] = [x for x in source_links if not (x["in_markdown"] or x["in_resources"])]
    cited_authors = root.xpath('//meta[translate(@name,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")="citation_author"]/@content')
    if cited_authors:
        r["source_citation_authors"] = cited_authors
        r["citation_authors_exact"] = cited_authors == page.get("authors", [])
    return r


def main():
    manifest_path = ROOT / "docs/research/crawl-samples.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    report = load(REPORT) if REPORT.exists() else {}
    rows = []
    for row in manifest["samples"]:
        if not relevant(row):
            continue
        item = {k: row.get(k) for k in ("id", "original_url", "final_url", "discipline", "content_kind", "status", "error", "raw_path", "output_path")}
        if row.get("raw_path"):
            raw = (ROOT / row["raw_path"]).read_bytes()
            item["raw_sha256"] = hashlib.sha256(raw).hexdigest()
            item["raw_sha256_matches_manifest"] = item["raw_sha256"] == row.get("raw_sha256")
            if raw.startswith(b"%PDF-"):
                try:
                    reader = PdfReader(ROOT / row["raw_path"])
                    item["pdf_pages"] = len(reader.pages)
                    item["pdf_metadata"] = {str(k): str(v) for k, v in (reader.metadata or {}).items()}
                except Exception as exc:
                    item["pdf_read_error"] = str(exc)
            if row.get("output_path"):
                item["baseline"] = check_page(row, raw, load(ROOT / row["output_path"]))
            fresh = ROOT / "data/quality-reparsed" / (row["id"] + ".json")
            if fresh.exists():
                item["reparsed_path"] = str(fresh.relative_to(ROOT)).replace("\\", "/")
                item["reparsed"] = check_page(row, raw, load(fresh))
        rows.append(item)
    report.update(
        reviewer="computer_science/programming/AI", status="in_progress",
        reviewed_at=datetime.now(timezone.utc).isoformat(),
        manifest="docs/research/crawl-samples.json", manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        corpus_rows=len(manifest["samples"]), bucket_rows=len(rows),
        counts=dict(Counter(x["status"] for x in rows)),
        method={"network_refetches": 0, "all_bucket_rows_deterministically_inspected": True,
                "semantic_review_all_documents": False,
                "source_selection": "explicit CS discipline plus known Stanford CS/MIT Python/arXiv attention URLs",
                "checks": ["captured SHA256", "exact plain-code string", "HTML pre block preservation", "inline code identifiers", "quiz choices", "source links", "citation authors", "PDF page and metadata inventory"],
                "code_comparison": "Plain code compares the complete decoded raw string, including all whitespace and terminal newlines. HTML pre comparison normalizes CRLF to LF and ignores terminal LF only; internal blank lines and horizontal indentation are exact.",
                "limitations": ["HTML coverage signals require source-specific manual interpretation", "No execution of untrusted examples", "PDF equations need visual review", "Only manually listed templates/anomalies were semantically reviewed"]},
        samples=rows,
    )
    report.setdefault("coverage", {})["deterministic_row_count"] = len(rows)
    report["coverage"]["all_pdf_pages_visually_reviewed"] = False
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"corpus_rows": report["corpus_rows"], "bucket_rows": len(rows), "counts": report["counts"], "reparsed": sum("reparsed" in r for r in rows)}, ensure_ascii=False))
    for item in rows:
        for variant in ("baseline", "reparsed"):
            if variant not in item:
                continue
            r = item[variant]
            print(item["id"], variant, r["kind"], "pre", r.get("code_blocks_exactly_present"), "/", r.get("source_pre_blocks"), "links_missing", len(r.get("links_missing_from_public_output", [])), "choices_missing", sum(not c["present"] for c in r.get("quiz_choices", [])), "replacement", r["replacement_characters"])


if __name__ == "__main__":
    main()
