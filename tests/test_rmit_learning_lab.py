import pytest

from local_crawler.extraction import extract_html_page


HOST = "https://learninglab.rmit.edu.au"
QUOTING = HOST + "/referencing/quoting/"
LINKING = HOST + "/writing-fundamentals/writing-paragraphs/usage-linking-words/"
SENTENCE = HOST + "/writing-fundamentals/writing-sentences/sentence-length/"
ENGINE = "markdownify:rmit-learning-lab-lesson"
QUOTE_STEPS = """<h2>How to insert a direct quote</h2><p>Follow these three steps.</p>
<ol><li>Copy the exact words.</li><li>Add quotation marks.</li><li>Cite the source.</li></ol>"""


def lesson(url, body, *, landmark='<a id="main-content"></a>'):
    return f"""<!doctype html><html><head><title>Example lesson</title>
    <link rel="canonical" href="{url}"></head><body>
    <main id="theme-main"><div id="page-content"><div class="row">
      <div class="col-xl-4"><nav>Sidebar navigation</nav></div>
      <div class="col-xl-8 order-first">{landmark}<h1>Lesson title</h1>
        <p class="lead">A substantive illustration of the authored lesson content.</p>
        {body}
        <nav class="btn-nav-container">Next tutorial</nav>
        <div id="additional-info">
          <blockquote class="complex"><a href="/references/example/">
            <div><h3>Source resource</h3><p>The resource offers useful context.</p></div>
          </a></blockquote>
          <div class="keyword-embed-contain">Keyword interface</div>
          <div id="embedModal">Embed this page</div>
        </div>
      </div>
    </div></div></main></body></html>""".encode()


def test_rmit_quoting_keeps_ordered_steps_and_the_related_resource():
    page = extract_html_page(lesson(QUOTING, QUOTE_STEPS), QUOTING)
    assert page["engine"] == ENGINE
    text = page["markdown"]
    assert "1. Copy the exact words.\n2. Add quotation marks.\n3. Cite the source." in text
    assert f"[Source resource]({HOST}/references/example/)" in text
    assert all(ui not in text for ui in ("Sidebar navigation", "Next tutorial", "Keyword interface", "Embed this page"))


def test_rmit_collapsed_linking_word_cards_keep_labels_and_items():
    body = """<blockquote><p><span class="highlight-1">Therefore<sup aria-hidden="true">1</sup>
      <span class="visually-hidden">Screen reader users, this is a linking word.</span></span>, it follows.</p></blockquote>
    <div class="accordion-item"><h2 id="head-common-linking-words-and-phrases-1">
    <button aria-controls="body-common-linking-words-and-phrases-1">Common linking words and phrases</button></h2>
    <div id="body-common-linking-words-and-phrases-1" aria-labelledby="head-common-linking-words-and-phrases-1"
      class="accordion-collapse collapse"><div class="card-body"><h3>Sequence</h3>
      <ul><li>First</li><li>Finally</li></ul></div></div></div>"""
    page = extract_html_page(lesson(LINKING, body), LINKING)
    assert page["engine"] == ENGINE
    assert "## Common linking words and phrases\n\n### Sequence\n\n- First\n- Finally" in page["markdown"]
    assert "**Therefore**" in page["markdown"] and "Screen reader users" not in page["markdown"]
    assert page["quality"]["math_count"] == 0


def test_rmit_sentence_example_keeps_legend_and_label():
    body = """<h2>Improved example</h2>
    <p class="visually-hidden">Screen reader users, this text uses visual highlights.</p>
    <div class="highlight-text"><div class="key"><ul aria-hidden="true"><li>1 Combination</li></ul></div>
    <div class="content">Topic sentence. <span class="highlight-1">The clauses stay together.<sup aria-hidden="true">1</sup><span class="visually-hidden">Screen reader users, this is a combined sentence.</span></span></div></div>"""
    page = extract_html_page(lesson(SENTENCE, body), SENTENCE)
    assert page["engine"] == ENGINE
    assert "- 1 Combination" in page["markdown"]
    assert "Topic sentence. **The clauses stay together. [1]**" in page["markdown"]
    assert "Screen reader users" not in page["markdown"]
    assert page["quality"]["math_count"] == 0


@pytest.mark.parametrize(("request_url", "canonical", "landmark"), [
    (QUOTING.replace("learninglab.rmit.edu.au", "example.org"), QUOTING, '<a id="main-content"></a>'),
    (HOST + "/referencing/paraphrasing/", HOST + "/referencing/paraphrasing/", '<a id="main-content"></a>'),
    (QUOTING, HOST + "/referencing/paraphrasing/", '<a id="main-content"></a>'),
    (QUOTING, QUOTING, '<a id="other-anchor"></a>'),
])
def test_rmit_selector_rejects_unverified_template(request_url, canonical, landmark):
    assert extract_html_page(lesson(canonical, QUOTE_STEPS, landmark=landmark), request_url)["engine"] != ENGINE
