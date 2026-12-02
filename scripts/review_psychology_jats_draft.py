"""Independently compare an in-memory reviewed patch against three frozen raws."""

import hashlib
import json
import re
import types
from pathlib import Path

from lxml import etree, html
from markdown_it import MarkdownIt

from local_crawler.jats import extract_jats

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "docs/research/expansion/reviews/incremental/20261130T145717Z"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    ep = ROOT / "docs/research/expansion/optimization/jats-citation-appendix-fix/evidence.json"
    e = json.loads(ep.read_text(encoding="utf-8"))
    module_path = ROOT / e["base"]["path"]
    original = module_path.read_bytes()
    assert digest(original) == e["base"]["sha256"]
    code = original.decode("utf-8")
    before = '            label = _plain(node) or ", ".join(targets)'
    after = '''            label = _plain(node)
            # A bibliography range can carry unlabeled intermediate targets.
            # Keep the links without inserting internal IDs into visible prose.
            if node.get("ref-type") == "bibr" and not label:
                return "".join(f'<a href="#{escape(target, quote=True)}"></a>'
                               for target in targets)
            label = label or ", ".join(targets)'''
    assert code.count(before) == 1
    code = code.replace(before, after)
    assert code.count('        if name == "fn":') == 1
    code = code.replace('        if name == "fn":', '        if name in {"fn", "app"}:')
    code = code.replace('"app-group", "app", "fn-group"', '"app-group", "fn-group"')
    # The author's temporary draft was saved with Windows CRLF, unlike the LF base.
    draft_bytes = code.replace("\n", "\r\n").encode()
    assert digest(draft_bytes) == e["draft_module_sha256"]
    mod = types.ModuleType("local_crawler._independent_jats_patch_review")
    mod.__package__ = "local_crawler"
    exec(compile(code, "<reviewed-in-memory-jats-draft>", "exec"), mod.__dict__)
    results = []
    for c in e["captures"]:
        raw = (ROOT / c["raw"]["path"]).read_bytes()
        old = json.loads((ROOT / c["original_page"]["path"]).read_text(encoding="utf-8"))
        envelope = etree.fromstring(raw)
        articles = envelope.findall("./article")
        assert envelope.tag == "pmc-articleset" and len(articles) == 1
        article_bytes = etree.tostring(articles[0], encoding="utf-8", with_tail=False)
        baseline = extract_jats(article_bytes, c["url"])
        fixed = mod.extract_jats(article_bytes, c["url"])
        assert digest(raw) == c["raw"]["sha256"]
        assert baseline["markdown"] == old["markdown"]
        assert digest(fixed["markdown"].encode()) == c["draft_markdown_sha256"]
        changes = sorted(k for k in set(baseline) | set(fixed) if baseline.get(k) != fixed.get(k))
        source = etree.fromstring(raw)
        row = {"capture_id": c["capture_id"], "raw_sha256": digest(raw), "old_markdown_sha256": digest(old["markdown"].encode()), "new_markdown_sha256": digest(fixed["markdown"].encode()), "saved_baseline_reproduced": True, "changed_fields": changes}
        if "citation" in c:
            empty = source.xpath('.//xref[@ref-type="bibr" and not(normalize-space())]')
            expected = old["markdown"]
            replacements = 0
            for target in dict.fromkeys(x.get("rid") for x in empty):
                before_link = f'<a href="#{target}">{target}</a>'
                replacements += expected.count(before_link)
                expected = expected.replace(before_link, f'<a href="#{target}"></a>')
            row["source_empty_citation_nodes"] = len(empty)
            row["exact_changes_are_only_unprinted_citation_labels"] = expected == fixed["markdown"]
            row["changed_labels"] = replacements
            rendered = html.fromstring("<div>" + MarkdownIt().render(fixed["markdown"]) + "</div>")
            row["first_range_visible_as_source"] = "(1–7)" in rendered.text_content()
            row["same_hrefs_in_source_order"] = re.findall(r'<a href="([^"]+)"', baseline["markdown"]) == re.findall(r'<a href="([^"]+)"', fixed["markdown"])
        else:
            target = c["appendix_target"]["id"]
            anchor = f'<a id="{target}"></a>\n\n'
            row["source_app_id_exists_once"] = len(source.xpath(f'.//app[@id="{target}"]')) == 1
            row["new_target_exists_once"] = fixed["markdown"].count(anchor) == 1
            row["only_change_is_app_anchor"] = fixed["markdown"].replace(anchor, "", 1) == old["markdown"]
            row["old_callout_href_still_present"] = f'href="#{target}"' in fixed["markdown"]
        row["unchanged_protected_fields"] = {k: baseline.get(k) == fixed.get(k) for k in ["title", "authors", "published_at", "doi", "identifiers", "body_hash", "body_prose_hash", "body_text_chars", "references", "tables", "figures", "math", "source_assets", "quality", "warnings"]}
        results.append(row)
    assert all(r["changed_fields"] == ["markdown"] and all(r["unchanged_protected_fields"].values()) for r in results)
    assert all(r.get("exact_changes_are_only_unprinted_citation_labels", True) and r.get("only_change_is_app_anchor", True) for r in results)
    report = {"schema_version": "psychology-jats-draft-independent-review-1", "status": "PASS_BOUNDED_EXACT_PATCH_SCOPE", "evidence_path": str(ep.relative_to(ROOT)).replace("\\", "/"), "evidence_sha256": digest(ep.read_bytes()), "base_sha256": digest(original), "draft_sha256": digest(draft_bytes), "draft_lf_code_sha256": digest(code.encode()), "draft_line_endings": "Author evidence SHA uses CRLF; code compiled from equivalent LF text in memory.", "cases": results, "method": "Compiled the exact hash-verified patch in an isolated in-memory module; compared original saved body, independent baseline extraction, and draft. No existing module or frozen output was changed.", "no_product_changes": module_path.read_bytes() == original, "no_network": True, "canonical_or_archive_reviewed": False, "limits": ["Three exact source cases; no claim all JATS documents are semantically validated.", "Source math/figures/tables remain unchanged, not visually or scientifically certified.", "Canonical saved-output and Archive.get/FTS follow-up remains required after integration."]}
    out = DIR / "psychology-jats-draft-independent-review.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(report["status"], digest(out.read_bytes()))
    for r in results:
        print(r["capture_id"], r["changed_fields"], r.get("changed_labels"), r.get("only_change_is_app_anchor"))


if __name__ == "__main__":
    main()
