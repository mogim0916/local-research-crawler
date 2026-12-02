"""Verify exact embedded-source provenance and collector admission on the saved lesson."""

from hashlib import sha256
import json
from pathlib import Path

import pytest

from local_crawler.extraction import extract_html_page
from scripts.collect_expansion_corpus import admission

ROOT = next(path for path in Path(__file__).resolve().parents
            if (path / "scripts/collect_expansion_corpus.py").is_file())
URL = "https://owl.excelsior.edu/grammar-essentials/sentence-structure/basic-sentence-structure/"
RAW_SHA = "5c3621681d9177ffd9793819dffc0361e0700e4037edfb0a9cbf2036c09e4ba5"
STATIC_SHA = "5a6aaaf84a301a545a2d064381cace307ae50888c3854820c6687ca1122a8cb0"
PAYLOAD_SHA = "2333c3ec3c13b370209649f07c9196e442b47d9fb16dff08101f959b6019ba59"


@pytest.fixture
def saved_lesson():
    docs = ROOT / "docs/research/expansion"
    raw_path = docs / "source-verification-batches/raw-excelsior-20261201-helper-a6c3" / f"{RAW_SHA}.html"
    candidates = docs / "proposals/writing-final-excelsior-uvu-primary-20261201.jsonl"
    if not raw_path.is_file() or not candidates.is_file():
        pytest.skip("Saved writing-lesson evidence is not installed.")
    raw = raw_path.read_bytes()
    assert sha256(raw).hexdigest() == RAW_SHA
    candidate, = [row for row in map(json.loads, candidates.read_bytes().splitlines()) if row["url"] == URL]
    assert candidate["count_as_main_text"] is True
    return raw, candidate


def test_present_h5p_source_is_recorded_and_static_lesson_is_held(saved_lesson):
    raw, candidate = saved_lesson
    page = extract_html_page(raw, URL)
    assert sha256(page["markdown"].encode("utf-8")).hexdigest() == STATIC_SHA
    assert page["full_text"] is False and page["content_scope"] == "partial_static_lesson"
    assert page["quality"]["embedded_h5p_read"] is False and page["quality"]["status"] == "needs_review"
    source, = page["embedded_h5p_sources"]
    assert source["source_field"] == "H5PIntegration.contents['cid-460'].jsonContent"
    assert source["source_value_type"] == "string"
    assert source["characters"] == source["utf8_bytes"] == 83_678
    assert source["utf8_sha256"] == PAYLOAD_SHA and source["status"] == "embedded_source_present_but_unread"
    assert "jsonContent" not in page["markdown"] and page["answer_markers"] == []
    assert admission(page, URL, "text/html", candidate) == (False, "explicit_non_full_text_scope")


def test_unbound_h5p_payload_does_not_create_a_verified_source_claim(saved_lesson):
    raw, candidate = saved_lesson
    changed = raw.replace(b'"cid-460":', b'"cid-461":', 1)
    assert changed != raw
    page = extract_html_page(changed, URL)
    assert sha256(page["markdown"].encode("utf-8")).hexdigest() == STATIC_SHA
    assert "embedded_h5p_sources" not in page
    assert page["quality"]["embedded_h5p_read"] is False
    assert page["full_text"] is False and page["content_scope"] == "partial_static_lesson"
    assert admission(page, URL, "text/html", candidate) == (False, "explicit_non_full_text_scope")
