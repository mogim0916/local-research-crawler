from base64 import b64encode
from pathlib import Path
import json

from lxml import html
import pytest

from markdown_it import MarkdownIt

from local_crawler.extraction import extract_html_page
from local_crawler.source_learning_html import clld_table_marker

ROOT = Path(__file__).resolve().parents[1]
COHORT = ROOT / "docs/research/expansion/cohorts/20261130T145717Z"


def rendered(page):
    return html.fromstring("<main>" + MarkdownIt("commonmark", {"html": True}).render(page["markdown"]) + "</main>")


def _saved_chapter(record_id):
    manifest = COHORT / "delta-all-new-ids.jsonl"
    if not manifest.is_file():
        pytest.skip("Saved expansion manifest is not installed.")
    tag = f'"id": "{record_id}"'.encode("utf-8")
    row = next(json.loads(line) for line in manifest.read_bytes().splitlines() if tag in line)
    assert row["id"] == record_id
    raw = ROOT / row["raw_path"]
    if not raw.is_file():
        pytest.skip("Saved expansion capture is not installed.")
    return row["final_url"], raw.read_bytes()


def test_matching_pressbooks_chapter_ignores_unreferenced_and_mismatched_templates():
    url, raw = _saved_chapter("exp-83a137e733844a1a610a")
    raw = raw.replace(b'<template id="term_145_195">', b'''
        <template id="term_145_999"><div class="glossary__definition" role="dialog" data-id="term_145_999">
        <div tabindex="-1"><p>Unreferenced template control.</p></div></div></template>
        <template id="term_145_195">''', 1).replace(b'data-id="term_145_195"', b'data-id="term_999_195"', 1)
    page = extract_html_page(raw, url)
    document = rendered(page)
    assert page["source_unit"]["type"] == "textbook_chapter"
    assert not document.xpath('//*[@id="term_145_999" or @id="term_145_195"]')
    assert "Unreferenced template control." not in document.text_content()
    assert "The use of illegal drugs or the use of prescription or over-the-counter drugs" not in document.text_content()
    assert document.xpath('//a[@href=$url]', url=url + "#term_145_195")
    assert document.xpath('//a[@href="#term_145_197"]')


def test_clld_svg_guard_matches_only_the_observed_legend_shapes():
    url, raw = _saved_chapter("exp-446fb05f4646f7787036")
    chapter = html.fromstring(raw)
    marker = chapter.xpath('//div[@class="span8"]//table//img')[0]
    assert clld_table_marker(marker, "wals-chapter"), url
    assert not clld_table_marker(marker, "generic")
    external_legend = html.Element("img", src=marker.get("src"))
    assert not clld_table_marker(external_legend, "wals-chapter")
    unrecognized = (b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40">'
                    b'<rect width="8" height="8"/></svg>')
    marker.set("src", "data:image/svg+xml;base64," + b64encode(unrecognized).decode())
    assert not clld_table_marker(marker, "wals-chapter")
