"""Scope controls for Excelsior writing-lesson print chrome and unread activity."""

import pytest

from local_crawler.extraction import extract_html_page


URL = "https://owl.excelsior.edu/grammar-essentials/sentence-structure/basic-sentence-structure/"
PRINT_PROMPT = ("After completing this activity, you may download or print a completion report that summarizes your "
                "results. To save a PDF copy of the report, click below and follow instructions for your browser.")


def fixture(*, canonical=URL, widget_title="Printing and Download Instructions", tabs=None):
    if tabs is None:
        tabs = ("Edge", "Firefox", "Google Chrome", "Internet Explorer", "Safari")
    nav = "".join(f"<span>{browser}</span>" for browser in tabs)
    return f'''<html><head><link rel="canonical" href="{canonical}"><title>Grammar Lesson</title></head>
    <body><main id="content"><div class="hu-pad group"><article class="type-page status-publish">
    <div class="entry themeform">
      <div class="h5p-iframe-wrapper"><iframe class="h5p-iframe" id="h5p-iframe-460"
      data-content-id="460" src="about:blank"></iframe></div>
      <div class="su-spoiler"><div class="su-spoiler-title">Transcript</div>
        <div class="su-spoiler-content"><h2>Clause example</h2>
        <p>This sentence has a subject and a verb and expresses a complete thought. Compare two examples and
        identify both parts in each sentence. See <a href="/related/">the related lesson</a>.</p>
        <p>Print the prompt and cut out the example for the class exercise.</p>
        <h2>Slides 14-23 — Multiple Choice Questions</h2><h2>Slide 24 — Summary Slide</h2></div>
      </div>
      <p>{PRINT_PROMPT}</p>
      <div class="su-spoiler"><div class="su-spoiler-title">{widget_title}</div>
        <div class="su-spoiler-content"><div class="su-tabs"><div class="su-tabs-nav">{nav}</div>
        <p>Open the browser-specific export menu and choose the PDF file option.</p></div></div>
      </div>
    </div></article></div></main></body></html>'''.encode()


def test_only_the_observed_print_panel_and_its_exact_prompt_are_removed():
    page = extract_html_page(fixture(), URL)
    markdown = page["markdown"]
    assert "browser-specific export menu" not in markdown
    assert PRINT_PROMPT not in markdown
    assert "Print the prompt and cut out the example for the class exercise." in markdown
    assert "[the related lesson](https://owl.excelsior.edu/related/)" in markdown
    assert "Slides 14-23 — Multiple Choice Questions" in markdown
    assert page["quality"]["embedded_h5p_read"] is False
    assert page["quality"]["status"] == "needs_review"
    assert any("H5P" in warning for warning in page["warnings"])


@pytest.mark.parametrize("url,canonical", [
    (URL.replace("owl.excelsior.edu", "example.org"), URL.replace("owl.excelsior.edu", "example.org")),
    (URL, URL.replace("basic-sentence-structure", "unrelated-lesson")),
    ("https://owl.excelsior.edu/grammar-essentials/sentence-structure/", URL),
])
def test_other_hosts_and_unbound_source_identity_keep_generic_output(url, canonical):
    page = extract_html_page(fixture(canonical=canonical), url)
    assert "browser-specific export menu" in page["markdown"]
    assert "embedded_h5p_read" not in page["quality"]


def test_non_grammar_route_marks_the_bound_activity_without_grammar_print_cleanup():
    url = URL.replace("grammar-essentials", "writing-process")
    page = extract_html_page(fixture(canonical=url), url)
    assert "browser-specific export menu" in page["markdown"]
    assert page["quality"]["adapter"] == "generic"
    assert page["quality"]["embedded_h5p_read"] is False
    assert page["content_scope"] == "partial_static_lesson"


@pytest.mark.parametrize("overrides", [
    {"widget_title": "Print and cut this exercise"},
    {"tabs": ("Activity", "Discussion", "Print Exercise")},
])
def test_unrelated_spoilers_and_unrecognized_print_templates_are_retained(overrides):
    page = extract_html_page(fixture(**overrides), URL)
    assert "browser-specific export menu" in page["markdown"]
    assert "Print the prompt and cut out the example for the class exercise." in page["markdown"]
    assert page["quality"]["embedded_h5p_read"] is False
