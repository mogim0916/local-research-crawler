from lxml import html
from markdown_it import MarkdownIt

from local_crawler.doc_sections import index_sections
from local_crawler.extraction import extract_html_page


URL = "https://publication.example/current/"
CLAUSE = "A sender MUST NOT generate elements that do not match the grammar."


def extract(body):
    return extract_html_page(
        ('<!doctype html><html><head><title>Public record</title></head><body>'
         + body + '</body></html>').encode(),
        URL,
    )


def test_structured_public_document_preserves_normative_flow_and_table_grid():
    page = extract(
        """<main>
        <nav><a href="#requirements">Wrong navigation heading</a></nav>
        <h1>Published specification</h1>
        <section id="rules"><h2 id="requirements"><a href="#requirements">Requirements</a></h2>
        <p>The key words “MUST” and “MUST NOT” are defined in <a href="/terms">Terms §2</a>.</p>
        <p>A sender <span>MUST NOT</span> generate elements that do not match the grammar.</p>
        <dl><dt>Frame</dt><dd>A 25-byte unit.</dd><dt>Marker</dt><dd>A 3-byte unit.</dd></dl>
        <ul><li><a href="/option">Required link-bearing item</a></li></ul>
        <p>With <code>frame_end</code> set, use x<sup>2</sup>.</p><pre>x = 0\ny = 25</pre>
        <p>Table follows.</p>
        <table><caption>Measured values</caption>
        <tr><th scope="col">Name</th><th scope="col">Quantity</th></tr>
        <tr><th rowspan="2">Length</th><td>55%</td></tr><tr><td>45%</td></tr>
        </table><p>Table ends here.</p>
        </section><section id="examples"><h2>Examples</h2><p>Use a complete frame.</p></section>
        </main>"""
    )
    markdown = page["markdown"]
    assert page["engine"] == "markdownify:generic-authored-body"
    assert markdown.index("## Requirements") < markdown.index("The key words") < markdown.index(CLAUSE)
    assert "Wrong navigation heading" not in markdown
    assert "With `frame_end` set, use x<sup>2</sup>." in markdown
    assert "x = 0\ny = 25" in markdown
    assert "[Required link-bearing item](https://publication.example/option)" in markdown
    assert markdown.index("Frame") < markdown.index("25-byte unit") < markdown.index("Marker")
    assert markdown.index("Table follows.") < markdown.index("<table>") < markdown.index("Table ends here.")
    table = html.fromstring(markdown[markdown.index("<table>"):markdown.index("</table>") + 8])
    assert table.xpath("./caption/text()") == ["Measured values"]
    assert table.xpath(".//tr[2]/th/@rowspan") == ["2"]
    assert table.xpath(".//td/text()") == ["55%", "45%"]
    assert "LOCALCRAWLERPROTECTED" not in markdown
    assert "본문 추출에서 위치가 유지되지 않은" not in markdown
    sections, _ = index_sections(markdown)
    section = next(section for section in sections if CLAUSE in markdown[section.start:section.end])
    assert section.heading_path == ("Published specification", "Requirements")


def test_declared_body_keeps_interview_question_after_ad_and_quoted_attribution():
    page = extract(
        """<article>
        <header><h1>Interview title</h1></header>
        <div itemprop="articleBody"><span>Introduction.<br><br>
        <div><script>Ad text must stay out.</script></div>Who measured the first sample?<br><br>
        Lee: We counted 29 units, including the three marked units.<br><br>
        <blockquote><p>The value did not exceed 29 units.</p>
        — Research desk, <a href="/bulletin">13 May 2025</a></blockquote></span></div>
        <aside><h2>Unrelated recommendation</h2></aside>
        </article>"""
    )
    md = page["markdown"]
    assert md.index("Introduction.") < md.index("Who measured the first sample?") < md.index("Lee: We counted 29")
    assert md.index("> The value did not exceed 29 units.") < md.index("— Research desk")
    assert "[13 May 2025](https://publication.example/bulletin)" in md
    assert "Ad text must stay out." not in md
    assert "Unrelated recommendation" not in md


def test_default_legacy_panel_preserves_hours_without_inactive_tabs():
    page = extract(
        """<div><div id="one" style="display:block;">
        <ul class="tab"><li><a href="#" onclick="show(1)">Widget label</a></li></ul>
        <h2>Visit</h2><p>Opened in 2010.</p>
        <table><tr><th>Hours</th><td>09:00–18:00</td></tr>
        <tr><th>Closed</th><td>Monday</td></tr></table></div>
        <div id="two" style="display:none"><h2>Hidden panel</h2><p>Hidden hours 01:12.</p></div>
        </div>"""
    )
    md = page["markdown"]
    assert "## Visit" in md and "Opened in 2010." in md
    assert "<th>Hours</th><td>09:00–18:00</td>" in md
    assert "<th>Closed</th><td>Monday</td>" in md
    assert "Widget label" not in md and "Hidden hours" not in md


def test_hidden_and_restricted_dom_never_promotes_protected_placeholders():
    page = extract(
        """<main><h1>Public record</h1>
        <nav><p>Navigation text.</p></nav><div role="navigation">Navigation clone</div>
        <section id="details"><h2>Details</h2><p>A 37-year-old reference was archived.</p>
        <template><h2>Injected template</h2></template>
        <div hidden><pre>Never append hidden code</pre></div>
        <div hidden aria-hidden="true"><table><tr><td rowspan="2">Never append hidden cells</td></tr></table></div>
        <div style="display: none !important"><b><p>Malformed hidden repeat</div>
        <div style="filter: blur(6px)"><p>Blurred fixture text</p></div>
        <div class="blurred_page"><p>Nonpublic fixture</p></div>
        <div class="paywall"><p>Subscription fixture</p></div>
        <div class="bot-only"><p>Bot-only fixture</p></div>
        <details><summary>Closed panel label</summary><p>Closed panel contents</p></details>
        <details open><summary>Open panel label</summary><p>Open panel contents</p></details>
        <a href="javascript:void(0)">Inert link label</a>
        </section><section id="second"><h2>Second section</h2><p>Visible section body.</p><p>Second public statement.</p></section></main>"""
    )
    md = page["markdown"]
    for forbidden in ("Navigation text", "Navigation clone", "Injected template", "Never append",
                      "Malformed hidden repeat", "Blurred fixture", "Nonpublic fixture", "Subscription fixture",
                      "Bot-only fixture", "javascript:"):
        assert forbidden not in md
    for expected in ("37-year-old", "Closed panel label", "Closed panel contents", "collapsed_by_default",
                     "Open panel contents", "Visible section body"):
        assert expected in md


def test_unscoped_page_keeps_density_path_and_discards_blur_and_hidden_code():
    page = extract(
        """<div><p>Ordinary visible text provides context. This page has no authored
        landmark or other evidence that an entire container is source body.</p>
        <div class="blurred_page"><pre>Hidden fallback code</pre><p>Restricted value</p></div></div>"""
    )
    assert page["engine"] == "markdownify:generic"
    assert "Hidden fallback code" not in page["markdown"]
    assert "Restricted value" not in page["markdown"]
    assert page["full_text"] is False
    assert page["content_scope"] == "suspect_text_extraction"


def test_links_inside_headings_are_kept_when_the_fragment_points_elsewhere():
    page = extract(
        """<main><h1>Source</h1>
        <section id="first"><h2 id="paragraph"><a href="/separate/#paragraph">Related subject</a></h2>
        <p>The first public paragraph establishes context.</p><p>The second retains scope.</p></section>
        <section id="next"><h2>Different authored section</h2><p>Local prose is available.</p></section>
        </main>"""
    )
    assert "## [Related subject](https://publication.example/separate/#paragraph)" in page["markdown"]


def test_link_lists_alone_do_not_establish_complete_authored_scope():
    page = extract(
        """<main><h1>Publication index</h1>
        <section id="first"><h2>Documents</h2><p><a href="/a">Document A</a></p>
        <p><a href="/b">Document B</a></p></section>
        <section id="next"><h2>More links</h2><p><a href="/c">Document C</a></p></section>
        </main>"""
    )
    assert page["engine"] == "markdownify:generic"



def test_spdx_rdfa_keeps_visible_legal_clauses_and_excludes_matching_template():
    raw = b"""<html xmlns:spdx="http://spdx.org/rdf/terms#"><body typeof="spdx:License">
        <div><h1>Public license</h1><h2>License text</h2>
        <div property="spdx:licenseText"><p>1. Definitions.</p>
        <p>A contributor MUST NOT issue two contradictory notices.</p>
        <p>2. A 45-day notice period applies.</p></div>
        <div property="spdx:standardLicenseTemplate" style="display:none">
        <pre>Hidden template variant says 30 days.</pre></div></div></body></html>"""
    md = extract_html_page(raw, URL)["markdown"]
    assert "# Public license" in md and "## License text" in md
    rendered = html.fromstring(MarkdownIt("commonmark").render(md))
    text = rendered.text_content()
    assert text.index("1. Definitions.") < text.index("MUST NOT issue") < text.index("45-day notice period")
    assert not rendered.xpath(".//ol")
    assert "30 days" not in md
