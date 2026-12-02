"""Offline natural-science source-fidelity checks, not scientific validation.

Reads captured bytes and baseline/reparsed JSON only. Writes this review's two
owned reports. Automated signals require model adjudication; page text checks
do not certify formula layout, visual content, or experimental instructions.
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
from urllib.parse import urljoin, urlsplit

from lxml import html
from pypdf import PdfReader
from trafilatura.utils import decode_file

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/research/reviews/natural_sciences.json"
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
SCIENCE = re.compile(r"\b(?:physics|biology|chemistry|mechanics|electromagnetism|biochemistry|genetics|thermodynamics)\b", re.I)
SYMBOLS = set("±−×÷≤≥≈≠∞∑∏∫√∂∇∆ΔαβγδεζηθικλμνξπρστυφχψωΑΒΓΘΛΠΣΦΨΩ°℃ℏÅ")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def norm(value):
    return " ".join(WORDS.findall(value.casefold()))


def markdown_words(value):
    value = re.sub(r'!?\[([^\]]*)\]\([^\n]*?\)', r'\1', value)
    # Do not mistake scientific comparisons such as c*dt < dx ... > 0 for
    # markup. Only the small explicit HTML vocabulary emitted for tables and
    # inline scientific scripts is removed from this lexical comparison.
    value = re.sub(r'</?(?:sup|sub|table|thead|tbody|tr|td|th|br)(?:\s+(?:rowspan|colspan)="\d+")?\s*/?>', '', value)
    return norm(value.replace('*', '').replace('`', ''))


def scientific_row(row):
    labels = " ".join(str(row.get(key, "")) for key in ("review_bucket", "bucket", "field", "subject", "category", "discipline"))
    if "natural_sciences" in labels or "natural-sciences" in labels:
        return True
    if row.get('discipline'):
        return False
    url = row.get("original_url", "")
    if re.search(r"ocw\.mit\.edu/courses/(?:5|7|8)-", url):
        return True
    if re.search(r"oyc\.yale\.edu/(?:physics|chemistry|ecology-and-evolutionary-biology|molecular-cellular-and-developmental-biology)/", url):
        return True
    return bool(SCIENCE.search(" ".join((row.get("title", ""), row.get("id", ""), labels))))


def html_scope(raw, url):
    tree = html.document_fromstring(decode_file(raw), parser=html.HTMLParser(no_network=True, recover=True))
    selectors = ['//*[@id="course-content-section"]', '//*[@id="expanded-description"]',
                 '//*[@id="course-description"]']
    selectors += ['//main', '//article'] if urlsplit(url).hostname == 'oyc.yale.edu' else ['//article', '//main']
    selectors.append('//body')
    for selector in selectors:
        nodes = tree.xpath(selector)
        if nodes:
            region = copy.deepcopy(nodes[0])
            break
    else:
        selector, region = "document", copy.deepcopy(tree)
    for node in list(region.xpath('.//nav|.//footer|.//style|.//button|.//form|.//noscript')):
        if node.getparent() is not None:
            node.drop_tree()
    return region, selector


def html_checks(raw, page, url):
    scope, selector = html_scope(raw, url)
    markdown = page.get("markdown", "")
    output_text = markdown_words(markdown)
    images = []
    public_images = page.get("images", [])
    public_image_sources = {item.get("src") for item in public_images}
    for node in scope.xpath('.//img[@src or @data-src]'):
        src = urljoin(url, node.get("src") or node.get("data-src", ""))
        alt = " ".join(node.get("alt", "").split())
        if re.search(r"(?:logo|icon|avatar|social)", alt + " " + src, re.I):
            continue
        figures = node.xpath('ancestor::figure[1]')
        caption = " ".join(figures[0].xpath('.//figcaption//text()')) if figures else ""
        images.append({"src": src, "alt": alt, "caption": caption[:1200],
                       "retained_source": src in markdown or src in public_image_sources,
                       "caption_in_markdown": not caption.strip() or norm(caption) in output_text})
    scripts = []
    for node in scope.xpath('.//sup|.//sub'):
        parent = node.getparent()
        scripts.append({"tag": node.tag, "value": node.text_content(),
                        "parent_text": " ".join(parent.text_content().split())[:500],
                        "parent_html": html.tostring(parent, encoding="unicode")[:1400]})
    explicit_math = []
    for node in scope.xpath('.//script[starts-with(@type,"math/tex")]|.//*[@data-tex]|.//*[local-name()="math"]'):
        value = node.get("data-tex") or node.text_content()
        explicit_math.append({"tag": node.tag, "text": value[:1600],
                              "literal_retained": value.strip() in markdown})
    for node in list(scope.xpath('.//script|.//iframe')):
        if node.getparent() is not None:
            node.drop_tree()
    symbols = Counter(ch for ch in scope.text_content() if ch in SYMBOLS)
    tables = []
    for i, table in enumerate(scope.xpath('.//table'), 1):
        rows = []
        for tr in table.xpath('.//tr'):
            cells = [" ".join(td.text_content().split()) for td in tr.xpath('./th|./td')]
            rows.append({"cells": [c if len(c) <= 500 else c[:500] + '…' for c in cells],
                         "source_cell_chars": [len(c) for c in cells],
                         "source_cell_sha256": [hashlib.sha256(c.encode('utf-8')).hexdigest() for c in cells],
                         "cell_display_truncated": [len(c) > 500 for c in cells],
                         "cells_present": [not norm(c) or norm(c) in output_text for c in cells]})
        merged = [{"text": " ".join(td.text_content().split()), "rowspan": td.get('rowspan'),
                   "colspan": td.get('colspan')} for td in table.xpath('.//td[@rowspan or @colspan]|.//th[@rowspan or @colspan]')]
        tables.append({"index": i, "rows": rows, "merged_source_cells": merged})
    safety = []
    for node in scope.xpath('.//p|.//li|.//h1|.//h2|.//h3|.//h4'):
        value = " ".join(node.text_content().split())
        if re.search(r"\b(safety|hazard|protective|goggles|fume hood|caution|warning)\b", value, re.I):
            safety.append({"source_text": value[:1400], "retained": norm(value) in output_text})
    paragraphs = list(dict.fromkeys(" ".join(n.text_content().split()) for n in scope.xpath('.//p|.//li')
                                  if len(norm(n.text_content()).split()) >= 12))
    missing = [p for p in paragraphs if norm(p) not in output_text]
    headings = [" ".join(n.text_content().split()) for n in scope.xpath('.//h1|.//h2|.//h3|.//h4')]
    return {"source_scope": selector, "source_scope_is_heuristic": selector in {'//article', '//main', '//body', 'document'},
            "source_headings": headings, "paragraphs_compared": len(paragraphs),
            "missing_full_paragraph_count": len(missing), "missing_full_paragraphs": [p[:500] for p in missing[:5]],
            "missing_paragraph_indices": [i + 1 for i, p in enumerate(paragraphs) if p in missing],
            "source_symbols": dict(symbols), "output_symbol_counts": {ch: markdown.count(ch) for ch in symbols},
            "source_sup_sub": scripts, "source_explicit_math": explicit_math,
            "source_images": images, "tables": tables, "safety_source_passages": safety,
            "references_headings": [h for h in headings if re.search('reference|bibliograph|reading', h, re.I)]}


def pdf_checks(raw_path, page):
    reader = PdfReader(raw_path)
    markdown = page.get("markdown", "")
    matches = list(re.finditer(r'^## Page (\d+)\s*\n', markdown, re.M))
    extracted = {int(m[1]): markdown[m.end():matches[i + 1].start() if i + 1 < len(matches) else None].strip()
                 for i, m in enumerate(matches)}
    pages = []
    for i, pdf_page in enumerate(reader.pages, 1):
        text = (pdf_page.extract_text() or "").strip()
        pages.append({"number": i, "raw_pypdf_chars": len(text), "page_marker_present": i in extracted,
                      "pypdf_text_exact": extracted.get(i, "") == text,
                      "replacement_characters": text.count("\ufffd"),
                      "head": text[:250], "tail": text[-250:]})
    return {"source_page_count": len(reader.pages), "marker_sequence": [int(m[1]) for m in matches],
            "expected_nonempty_sequence": [p['number'] for p in pages if p['raw_pypdf_chars']],
            "pages": pages, "layout_visually_verified_by_script": False,
            "note": "Same pypdf text comparison checks pipeline truncation/order only, not independent formula fidelity."}


def output_review(row, path, raw):
    if not path or not (ROOT / path).exists():
        return {"status": "output_unavailable", "path": path}
    page = read_json(ROOT / path)
    markdown = page.get('markdown', '')
    result = {"status": "inspected_deterministically", "output_path": path,
              "output_sha256": hashlib.sha256((ROOT / path).read_bytes()).hexdigest(),
              "engine": page.get('engine'), "chars": len(markdown), "title": page.get('title'),
              "warnings": page.get('warnings', []), "quality": page.get('quality'),
              "replacement_characters": markdown.count('\ufffd'),
              "protected_token_leaked": "LOCALCRAWLERPROTECTED" in markdown}
    url = row.get('final_url') or row['original_url']
    if raw.startswith(b'%PDF-'):
        result['pdf'] = pdf_checks(ROOT / row['raw_path'], page)
    elif 'html' in row.get('content_type', ''):
        result['html'] = html_checks(raw, page, url)
    else:
        result['scope_limit'] = 'No specialized scientific comparator for this content type.'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', default='docs/research/crawl-samples.json')
    parser.add_argument('--reparsed', default='docs/research/reparsed-samples.json')
    parser.add_argument('--ids', nargs='*', default=[])
    args = parser.parse_args()
    manifest = read_json(ROOT / args.manifest)
    fresh = read_json(ROOT / args.reparsed) if (ROOT / args.reparsed).exists() else {'samples': []}
    fresh_by_id = {r['id']: r for r in fresh['samples']}
    rows = [r for r in manifest['samples'] if scientific_row(r) or r['id'] in args.ids]
    old = read_json(OUT) if OUT.exists() else {}
    results = []
    for row in rows:
        record = {"id": row['id'], "url": row['original_url'], "collection_status": row['status'],
                  "raw_path": row.get('raw_path'), "manifest_raw_sha256": row.get('raw_sha256')}
        if not row.get('raw_path'):
            record.update(status='source_unavailable', error=row.get('error'))
            results.append(record)
            continue
        try:
            raw = (ROOT / row['raw_path']).read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            record.update(status='source_compared', raw_sha256=digest, raw_hash_matches=digest == row.get('raw_sha256'))
            record['baseline'] = output_review(row, row.get('output_path'), raw)
            newer = fresh_by_id.get(row['id'])
            record['fresh'] = output_review(row, newer.get('output_path') if newer else None, raw)
            if newer:
                record['fresh'].update(manifest_status=newer.get('status'),
                                       manifest_error=newer.get('error'),
                                       same_captured_raw_hash=newer.get('raw_sha256') == digest)
            if all(record[key]['status'] == 'output_unavailable' for key in ('baseline', 'fresh')):
                record['status'] = 'source_available_output_unavailable'
        except Exception as exc:
            record.update(status='review_error', error=f'{type(exc).__name__}: {exc}')
        results.append(record)
    report = {"reviewed_at": datetime.now(timezone.utc).isoformat(), "reviewer": "natural_sciences",
              "status": "in_progress", "manifest": args.manifest, "reparsed_manifest": args.reparsed,
              "source_manifest_sha256": hashlib.sha256((ROOT / args.manifest).read_bytes()).hexdigest(),
              "reparsed_manifest_sha256": hashlib.sha256((ROOT / args.reparsed).read_bytes()).hexdigest() if (ROOT / args.reparsed).exists() else None,
              "reprocessed_at": fresh.get('reprocessed_at'),
              "extraction_revision_sha256": fresh.get('extraction_revision_sha256'),
              "method": "Offline deterministic comparisons for every matched row; manual adjudication and visual pages recorded separately.",
              "scope_note": "Physics/biology/chemistry robustness coverage; these domains are not confirmed user coursework.",
              "summary": {"manifest_rows": len(manifest['samples']), "matching_rows": len(rows),
                          "statuses": dict(Counter(r['status'] for r in results)),
                          "fresh_available": sum(r.get('fresh', {}).get('status') == 'inspected_deterministically' for r in results)},
              "coverage_gaps": old.get('coverage_gaps', []), "manual_findings": old.get('manual_findings', []),
              "manual_reviews": old.get('manual_reviews', []),
              "coverage": {"deterministic_row_count": len(rows),
                           "manual_sample_ids": sorted({r['sample_id'] for r in old.get('manual_reviews', [])}),
                           "pdf_visual_spots": old.get('coverage', {}).get('pdf_visual_spots', []),
                           "all_pdf_pages_visually_reviewed": False},
              "results": results}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    # Preserve the hand-written narrative after it exists.
    md = OUT.with_suffix('.md')
    if not md.exists():
        md.write_text('# Natural sciences source-fidelity review\n\nStatus: in progress. Expanded corpus and same-raw reparse pending.\n\n'
                      'Physics, biology and chemistry are robustness domains, not confirmed user coursework. '
                      'The JSON report distinguishes every automated comparison from later manual reviews. '
                      'No scientific-correctness or experimental-safety certification is made.\n', encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=True))


if __name__ == '__main__':
    main()
