from base64 import b64decode
from hashlib import sha256

from lxml import html
from markdown_it import MarkdownIt

from local_crawler import extraction, html_images


URL = "https://example.org/guide"
PNG64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+nm3QAAAAASUVORK5CYII="
PNG = b64decode(PNG64)
PICTURE = "data:image/png;base64," + PNG64


def _release(content: str) -> bytes:
    return f"""<!doctype html><html><head><title>Release notes</title></head><body>
      <div><h1>Other content</h1><p>Sibling content must stay out.</p></div>
      <div><h1>Release notes</h1><p>These release notes describe the changes in this edition.</p>
        <section><h2>Measurement</h2><p>The baseline is not 80 seconds.</p>
          <h3>Project with 27 modules</h3>
          <table><caption>Timing by version</caption><thead><tr><th scope="col">Version</th>
          <th scope="col">Time</th></tr></thead><tbody><tr><th scope="row">2.5</th><td>18</td></tr></tbody></table>
          {content}
        </section>
        <section><h2>Example</h2><p>The explanation introduces the following exact example.</p>
          <pre>v = "2.5"
print(v)</pre><p>The example does not request network access.</p>
        </section>
      </div>
    </body></html>""".encode()


def test_standalone_authored_document_keeps_grid_code_scope_and_visual_limit():
    raw = _release(f"""<figure><img src="{PICTURE}" alt=""><figcaption>Raw chart with 27 modules
                 <span hidden>Hidden number 9999</span></figcaption></figure>""")
    page = extraction.extract_html_page(raw, URL)
    md = MarkdownIt("commonmark", {"html": True}).render(page["markdown"])
    body = html.fragment_fromstring(md, create_parent=True)
    assert body.xpath("./h1/text() | ./h2/text() | ./h3/text()") == [
        "Release notes", "Measurement", "Project with 27 modules", "Example",
    ]
    assert body.xpath(".//table/caption/text()") == ["Timing by version"]
    assert body.xpath(".//th[@scope='row']/text()") == ["2.5"]
    assert body.xpath(".//td/text()") == ["18"]
    assert body.xpath(".//pre/code/text()") == ['v = "2.5"\nprint(v)\n']
    assert "Sibling content" not in page["markdown"] and "9999" not in page["markdown"]
    assert "data:image" not in str(page)
    assert page["quality"]["visual_unread"] is True
    asset, = page["embedded_images"]
    assert asset["sha256"] == sha256(PNG).hexdigest()
    assert asset["source"]["raw_sha256"] == sha256(raw).hexdigest()
    assert asset["source"]["url"] == URL
    assert asset["source"]["img_ordinal"] == 1
    assert asset["source"]["attribute"] == "src"
    assert asset["heading_path"] == ["Release notes", "Measurement", "Project with 27 modules"]
    assert asset["declared_alt"] == ""
    assert asset["caption"] == "Raw chart with 27 modules"


def test_embedded_image_budget_and_restricted_sources(monkeypatch):
    monkeypatch.setattr(html_images, "_EMBEDDED_IMAGE_TOTAL_BYTES", len(PNG))
    raw = _release(f"""
        <img src="data:image/svg+xml;base64,PHN2Zz4=">
        <img src="data:image/png;base64,!!">
        <img src="{PICTURE.replace('image/png', 'image/gif')}">
        <div class="paywall"><img src="{PICTURE}" alt="restricted"></div>
        <div hidden><img src="{PICTURE}" alt="hidden"></div>
        <div aria-hidden="true"><img src="{PICTURE}" alt="aria-hidden"></div>
        <div style="filter: blur(1px)"><img src="{PICTURE}" alt="blurred"></div>
        <img src="{PICTURE}" alt="Declared">
        <img src="{PICTURE}" alt="Over remaining budget">
    """)
    page = extraction.extract_html_page(raw, URL)
    asset, = page["embedded_images"]
    assert asset["source"]["img_ordinal"] == 8
    assert asset["declared_alt"] == "Declared"
    assert page["embedded_image_count"] == 5 and page["embedded_images_omitted"] == 4
    assert "data:image" not in str(page)


def test_game_icon_preserves_only_declared_inline_source_token():
    raw = b"""<!doctype html><html><head><title>Rules</title></head><body>
      <article><header><h1>Rules</h1><time>May 10, 2026</time>
        <a rel="author" href="/author">Source Author</a><a href="/share">Share</a>
      </header>
        <div class="article-body"><h2>Costs</h2>
          <p>The ability doesn't use the <mana-icon mana="T"></mana-icon> symbol.</p>
          <p>Known text: <mana-icon mana="X">Authored text</mana-icon>.
           <mana-icon mana="https://user:token@example.org"></mana-icon></p>
          <p hidden><mana-icon mana="H"></mana-icon> Hidden prose</p>
          <div><mana-icon mana="S"></mana-icon> Outside inline prose.</div>
          <p><code>literal &lt;mana-icon mana="R"&gt;</code></p>
        </div>
      </article></body></html>"""
    page = extraction.extract_html_page(raw, URL)
    assert "doesn't use the T symbol" in page["markdown"]
    assert "Authored text" in page["markdown"] and "May 10, 2026" in page["markdown"]
    assert "[Source Author](https://example.org/author)" in page["markdown"]
    assert "Share" not in page["markdown"]
    assert "token@example.org" not in page["markdown"] and "Hidden prose" not in page["markdown"]
    assert "S Outside inline" not in page["markdown"]
    observation, = page["inline_symbols"]
    assert observation["tag"] == "mana-icon"
    assert observation["attribute"] == "mana"
    assert observation["literal"] == "T" and observation["source_line"] > 1


def test_separate_title_and_authored_content_exclude_notices_and_sibling_chrome():
    raw = b"""<!doctype html><html class="show-breadcrumb"><head><title>Official Guide</title></head>
      <body><main role="main"><div>
        <div class="content"><h1>Official Guide</h1></div>
        <p hidden>Hidden authorization notice.</p>
        <nav><a href="/other">Unrelated card</a></nav>
        <div class="content">
          <blockquote><a href="/terms">The actual policy quotation</a></blockquote>
          <p>This rule applies to version 7.0 and does not apply before release.</p>
          <h2>Test conditions</h2>
          <table><tr><th scope="col">Result</th></tr><tr><td>zero</td></tr></table>
          <ol><li><a href="/resource"><div><h3>Source resource</h3><p>Published guide</p></div></a></li></ol>
        </div>
      </div></main></body></html>"""
    page = extraction.extract_html_page(raw, URL)
    assert page["markdown"].startswith("# Official Guide\n")
    assert "> [The actual policy quotation](https://example.org/terms)" in page["markdown"]
    assert "does not apply before release" in page["markdown"]
    assert "Hidden authorization notice" not in page["markdown"]
    assert "Unrelated card" not in page["markdown"]
    md = MarkdownIt("commonmark", {"html": True}).render(page["markdown"])
    body = html.fragment_fromstring(md, create_parent=True)
    assert body.xpath(".//li/h3/a[@href='https://example.org/resource']/text()") == ["Source resource"]



def test_wiki_h1_is_from_main_without_promoting_navigation():
    raw = b"""<!doctype html><html><head><meta name="generator" content="MediaWiki 1.40">
      <title>Guide</title></head><body><main><h1 id="firstHeading"><span>Guide</span></h1>
        <div id="mw-content-text"><div class="mw-parser-output">
          <div id="toc" role="navigation"><h2>Contents</h2><a href="#steps">Steps</a></div>
          <h2 id="steps">Steps</h2><p>The source records separate cases for two tests.</p>
        </div></div>
      </main></body></html>"""
    page = extraction.extract_html_page(raw, URL)
    assert page["markdown"].startswith("# Guide\n")
    assert "## Steps" in page["markdown"]
    assert "Contents" not in page["markdown"]


def test_gallery_records_dimensions_only_on_visible_figure_link():
    raw = b"""<!doctype html><html><head><title>Gallery</title></head>
      <body><article><div class="article-body"><h2>About the gallery</h2>
        <p>This is the description of the preserved source gallery on this page.</p>
        <figure><a href="/full.png" data-size="1920x1038"><img src="/thumb.png" alt="Cover"></a>
          <figcaption>Declared caption</figcaption></figure>
        <figure hidden><a href="/private.png" data-size="12x24"><img src="/private-sm.png" alt="Private"></a>
          <figcaption>Hidden caption</figcaption></figure>
        <figure><a href="https://user:token@example.org/file.png" data-size="999x999">
          <img src="/other-thumb.png" alt="Other"></a></figure>
      </div></article></body></html>"""
    page = extraction.extract_html_page(raw, URL)
    image, other = page["images"]
    assert image == {
        "src": "https://example.org/thumb.png", "alt": "Cover", "caption": "Declared caption",
        "linked_src": "https://example.org/full.png", "linked_size_raw": "1920x1038",
    }
    assert "linked_src" not in other and "linked_size_raw" not in other
    assert "user:token" not in page["markdown"]
