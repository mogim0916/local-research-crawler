from hashlib import sha256
import json

import pytest

from local_crawler.extraction import extract_html_page
from scripts.collect_expansion_corpus import admission


URL = "https://owl.excelsior.edu/writing-process/audience-awareness/analyzing-your-audience/"
PAYLOAD = '{"pagesList":[{"library":"Unknown.Activity 1.0"}]}'
IFRAME = ('<div class="h5p-iframe-wrapper"><iframe src="about:blank" id="h5p-iframe-27" '
          'class="h5p-iframe" data-content-id="27"></iframe></div>')
INSTRUCTIONS = ("Readers can examine the instructions and consider how they apply to their own writing. "
                "The activity asks participants to reflect carefully on prior knowledge and expectations.")


def lesson(*, canonical=URL, embed=IFRAME, elsewhere="", content_id="27", script_count=1):
    assignment = json.dumps({"contents": {f"cid-{content_id}": {"jsonContent": PAYLOAD}}})
    script = f"<script>H5PIntegration = {assignment};</script>"
    instructions = "".join(f"<p>Paragraph {number}. {INSTRUCTIONS}</p>" for number in range(14))
    return f'''<html><head><meta charset="utf-8"><link rel="canonical" href="{canonical}">
    <title>Analyzing Your Audience</title>{script * script_count}</head><body><main id="content">
    <div class="hu-pad"><article class="type-page status-publish"><h1>Analyzing Your Audience</h1>
    <div class="entry themeform">{instructions}{embed}</div>
    </article></div></main>{elsewhere}</body></html>'''.encode()


def test_exact_published_non_grammar_embed_adds_metadata_and_blocks_complete_lesson():
    page = extract_html_page(lesson(), URL)
    control = extract_html_page(lesson(embed=""), URL)
    assert page["markdown"] == control["markdown"]
    assert page["engine"] == control["engine"] == "markdownify:generic"
    assert page["full_text"] is False and page["content_scope"] == "partial_static_lesson"
    assert page["quality"]["embedded_h5p_read"] is False
    payload, = page["embedded_h5p_sources"]
    assert payload["source_field"] == "H5PIntegration.contents['cid-27'].jsonContent"
    assert payload["utf8_sha256"] == sha256(PAYLOAD.encode()).hexdigest()
    assert payload["status"] == "embedded_source_present_but_unread"
    assert admission(control, URL, "text/html") == (True, "substantive_html_main_text")
    assert admission(page, URL, "text/html") == (False, "explicit_non_full_text_scope")


@pytest.mark.parametrize("raw,url", [
    (lesson(), URL.replace("owl.excelsior.edu", "owl.excelsior.edu.example")),
    (lesson(canonical=URL + "other"), URL),
    (lesson(embed="", elsewhere=IFRAME), URL),
    (lesson(embed=IFRAME.replace('id="h5p-iframe-27"', 'id="h5p-iframe-28"')), URL),
    (lesson(embed=IFRAME.replace('src="about:blank"', 'src="https://example.org/activity"')), URL),
])
def test_nonmatching_embed_never_marks_the_lesson_partial(raw, url):
    page = extract_html_page(raw, url)
    assert "embedded_h5p_sources" not in page and "embedded_h5p_read" not in page["quality"]
    assert page.get("content_scope") != "partial_static_lesson"


@pytest.mark.parametrize("kwargs", [{"content_id": "99"}, {"script_count": 2}])
def test_exact_iframe_with_missing_or_ambiguous_payload_holds_without_verifying_it(kwargs):
    page = extract_html_page(lesson(**kwargs), URL)
    assert "embedded_h5p_sources" not in page
    assert page["full_text"] is False and page["content_scope"] == "partial_static_lesson"
    assert page["quality"]["embedded_h5p_read"] is False
