import pytest
from lxml import html
from markdown_it import MarkdownIt

from local_crawler.extraction import extract_html_page

URL = "https://example.org/document"


def _extract(title, body):
    source = f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>"
    return extract_html_page(source.encode(), URL)


def _render(page):
    rendered = MarkdownIt("commonmark", {"html": True}).render(page["markdown"])
    return html.fragment_fromstring(rendered, create_parent=True)


@pytest.mark.parametrize("wrapper", ["div", "section"])
def test_public_intro_outside_listing_preserves_lead_and_credit(wrapper):
    header_open = "<div>" if wrapper == "div" else ""
    header_close = "</div>" if wrapper == "div" else ""
    page = _extract("Read River Archive Online – Publisher", f"""
      <section id="description">
        {header_open}
        <div><a href="/genre">Genre selector</a><a href="/buy">All products</a></div>
        <h2>River Archive</h2>
        <div>The archive does not cover the northern valley before 1901.</div>
        {header_close}
        <div>Curated by <em>Source Curator</em> <span>|</span>
          <a href="#synopsis" data-toggle="#synopsis">Expand the synopsis</a></div>
        <div id="synopsis" data-toggle-state="off"><p>Unverified collapsed material.</p></div>
        <div class="spoiler"><p>Unverified spoiler material.</p></div>
        <div aria-hidden="true"><p>Unverified accessibility-hidden material.</p></div>
        <div style="filter: blur(2px)"><p>Unverified blurred material.</p></div>
        <script type="application/json">{{"answer": "Unverified script material"}}</script>
      </section>
      <section id="products"><h2>Buy River Archive</h2><article>Offer: 12 copies.</article></section>
    """)
    body = _render(page)
    assert body.xpath("./h2/text()") == ["River Archive"]
    assert body.xpath("./p[1]/text()") == ["The archive does not cover the northern valley before 1901."]
    assert body.xpath("./p[2]/em/text()") == ["Source Curator"]
    for excluded in ("Offer", "selector", "All products", "Unverified", "Expand the synopsis"):
        assert excluded not in page["markdown"]


def test_title_alone_and_ambiguous_intro_do_not_replace_a_real_article():
    lead = "<h2>Wild Rivers</h2><p>Long tag line that happens to repeat the page title.</p>"
    page = _extract("Wild Rivers", f"""
      <section id="promo-one">{lead}</section><section id="promo-two">{lead}</section>
      <article><h1>Wild Rivers</h1><p>The actual article describes how rivers carve valleys.</p></article>
    """)
    assert "actual article describes how rivers carve valleys" in page["markdown"]
    assert "tag line" not in page["markdown"]


def test_legacy_table_series_preserves_grid_headings_and_separate_versions():
    page = _extract("Record", """
      <nav><a href="/menu">Navigation marker</a></nav>
      <div><h1>Broadcast record</h1><table><caption>First recorded dates</caption>
        <tr><td><b>Identifier</b></td><td><b>Transmission</b></td></tr>
        <tr><td>25</td><td rowspan="2"><a href="/proof">03/20/1996</a></td></tr>
        <tr><td>26</td></tr>
        <tr hidden><td colspan="2">Invisible fake entry</td></tr>
      </table><h1>Alternate record</h1><table><thead>
        <tr><th scope="col">Identifier</th><th scope="col">Release</th></tr></thead>
        <tr><td>25’</td><td>08/12/1998</td></tr>
        <tr><td>26’</td><td>09/09/1998</td></tr>
      </table><p>Do not treat these records as the same release.</p></div>
    """)
    body = _render(page)
    assert body.xpath("./h1/text()") == ["Broadcast record", "Alternate record"]
    first, second = body.xpath("./table")
    assert first.xpath("./caption/text()") == ["First recorded dates"]
    assert first.xpath("./tr[1]/td/b/text()") == ["Identifier", "Transmission"]
    assert first.xpath("./tr[2]/td[@rowspan='2']/a/@href") == ["https://example.org/proof"]
    assert [cell.text_content().strip() for cell in first.xpath("./tr[position() > 1]/td[1]")] == ["25", "26"]
    assert second.xpath("./thead/tr/th[@scope='col']/text()") == ["Identifier", "Release"]
    assert [cell.text_content().strip() for cell in second.xpath("./tr/td[1]")] == ["25’", "26’"]
    assert "Do not treat these records as the same release." in page["markdown"]
    assert "Invisible fake entry" not in page["markdown"] and "Navigation marker" not in page["markdown"]


def test_addressable_clause_document_preserves_nested_numbering_and_safe_anchors():
    page = _extract("Conditions – Publisher", """
      <article><h1>Donation appeal</h1><p>Support this project.</p></article>
      <main><div>Separate license notice.</div><div id="conditions"><h2 id="terms">Conditions</h2>
        <p>Definitions apply throughout the text.</p>
        <h3 id="section1">First condition</h3>
        <ol type="a" start="2"><li id="scope"><strong>Scope.</strong> No exemption applies.
          <ol><li id="duration" value="3">The period is 14 days after notice, not after sending it.
           See <a href="#section2">Second condition</a>. The expression <code>f(t)</code> is literal.
           H<sub>2</sub>O is a separate example.
           <math><mtext>&lt;formula&gt;</mtext></math>
           <span data-tex="&lt;svg onload='bad'&gt;">Display replacement.</span>
           <img src="javascript:alert(1)" onerror="alert(2)">
           <a href="javascript:alert(3)" onclick="alert(4)">Untrusted hyperlink</a>
           <span data-state="closed">Uncertain CSS text</span>
           <style>.example { display: none }</style>
          </li></ol>
        </li></ol>
        <h3 id="section2">Second condition</h3>
        <ol><li id="notice"><blockquote><p>“Retain the original quote.”</p></blockquote></li></ol>
      </div></main>
    """)
    body = _render(page)
    assert body.xpath("./h3/text()") == ["First condition", "Second condition"]
    assert body.xpath("./p/a/@id") == ["terms", "section1", "section2"]
    assert body.xpath(".//ol[@type='a'][@start='2']/li[@id='scope']/ol/li[@value='3']/@id") == ["duration"]
    assert body.xpath(".//li[@id='duration']/a[@href]/@href") == [URL + "#section2"]
    assert body.xpath(".//li[@id='duration']/code[1]/text()") == ["f(t)"]
    assert body.xpath(".//li[@id='duration']/sub/text()") == ["2"]
    assert body.xpath(".//li[@id='duration']/code[2]/text()") == [
        "<math><mtext>&lt;formula&gt;</mtext></math>",
    ]
    assert not body.xpath(".//svg")
    assert "<svg onload='bad'>" in body.text_content()
    assert "14 days after notice, not after sending it." in body.text_content()
    assert body.xpath(".//blockquote/p/text()") == ["“Retain the original quote.”"]
    for excluded in ("Separate license notice", "Donation appeal", "Uncertain CSS text", "javascript:",
                     "onclick=", "onerror=", "LOCALCRAWLERPROTECTED", "<style"):
        assert excluded not in page["markdown"]


def test_recovered_intro_image_inventory_tracks_only_retained_source_nodes():
    image = ("data:image/png;base64,"
             "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nm3QAAAAASUVORK5CYII=")
    page = _extract("Public Record", f"""
      <section id="description">
        <figure><img src="{image}" alt="Ribbon image"></figure>
        <h2>Public Record</h2>
        <p>The record describes the physical boundary as it appears on the map.</p>
        <figure>
          <img src="{image}" alt="Declared map">
          <figcaption>Verified caption text<span data-state="closed">Uncertain CSS caption.</span></figcaption>
        </figure>
        <div class="spoiler"><img src="{image}" alt="Spoiler image"></div>
      </section>
      <section><article>Other card</article></section>
    """)
    asset, = page["embedded_images"]
    assert page["embedded_image_count"] == 1
    assert asset["source"]["img_ordinal"] == 2
    assert asset["heading_path"] == ["Public Record"]
    assert asset["declared_alt"] == "Declared map"
    assert asset["caption"] == "Verified caption text"
    assert "data:image/" not in str(page)
