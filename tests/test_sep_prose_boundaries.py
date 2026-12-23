from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_sites import _prepare_sep_prose


URL = "https://plato.stanford.edu/entries/novel-example/"
PROSE = "This example illustrates why the boundary between prose and notation matters to readers."
ALT = "Diagram detail describing each connection in the example. " * 20 + "Final comparator is C=7."


def entry(alt=ALT, article_content="article-content"):
    return f'''<html><head><title>Novel SEP example</title></head><body>
    <div id="article"><div id="{article_content}"><div id="aueditable"><h1>Novel SEP example</h1>
    <div id="preamble"><p>{PROSE} Authors<em>.</em> Our cited paragraph continues.</p></div>
    <div id="main-text"><p>{PROSE} The equation 7
    + 3 = 10 is used in section 9<strong>.4.</strong></p>
    <ol><li>First actual item.</li><li>Second actual item.</li></ol>
    <pre>7
    + 3 = 10</pre><p>Read <a href="../neighbor/">the related entry</a>.</p>
    <div id="fig5" class="figure"><img src="figure.png" alt="{alt}"></div>
    </div><div id="bibliography"><h2>Bibliography</h2><ul>
    <li>Writer, F., <em>Example text</em>, revised edition,
    2024.</li><li>Writer, G., <em>Another text</em>.</li>
    </ul></div></div></div></div></body></html>'''.encode()


def test_sep_structural_scopes_preserve_formula_prose_emphasis_reference_and_real_lists():
    page = extract_html_page(entry(), URL)
    rendered = html.fragment_fromstring(MarkdownIt("commonmark").render(page["markdown"]), create_parent=True)
    normalized = lambda node: " ".join(node.text_content().split())  # noqa: E731
    equation, = rendered.xpath('.//p[contains(.,"7 + 3 = 10")]')
    assert "section 9.4." in normalized(equation)
    assert equation.xpath('./strong/text()') == [".4."]
    assert rendered.xpath('.//p[contains(.,"Authors.")]/em/text()') == ["."]
    assert [normalized(node) for node in rendered.xpath('.//ol/li')] == ["First actual item.", "Second actual item."]
    assert "revised edition, 2024." in normalized(rendered.xpath('.//li[contains(.,"Writer, F.")]')[0])
    assert rendered.xpath('.//pre/code/text()') == ["7\n    + 3 = 10\n"]
    assert rendered.xpath('.//a[@href="https://plato.stanford.edu/entries/neighbor/"]/text()') == ["the related entry"]
    assert page["images"][0]["alt"] == ALT and not page["images_truncated"]


def test_sep_scope_preprocessing_keeps_explicit_breaks_and_code_bytes():
    main = html.fragment_fromstring('<div><p>Line<br>2\n+ 3 = 5 and <code>7\n+ 9 = 16</code></p>'
                                    '<p style="white-space: pre">7\n+ 3 = 10</p></div>')
    empty = html.fragment_fromstring('<div></div>')
    _prepare_sep_prose(main, empty, empty)
    assert main.xpath('.//br/following-sibling::text()[1]') == ["2 + 3 = 5 and "]
    assert main.xpath('.//code/text()') == ["7\n+ 9 = 16"]
    assert main.xpath('.//p[@style]/text()') == ["7\n+ 3 = 10"]


def test_sep_long_figure_alt_budget_reports_clipping_separately_from_inventory_count():
    alt = "Unviewed diagram. " * 260 + "Tail."
    page = extract_html_page(entry(alt), URL)
    image, = page["images"]
    assert image["alt"] == alt[:4096]
    assert image["alt_truncated"] is True and image["alt_source_characters"] == len(alt)
    assert not page["images_truncated"] and page["image_count"] == 1


@pytest.mark.parametrize(("raw", "url"), [
    (entry(), URL.replace("plato.stanford.edu", "plato.stanford.edu.example")),
    (entry(), URL.replace("/entries/", "/unrelated/")),
    (entry(article_content="other-content"), URL),
])
def test_sep_nonmatching_site_or_article_does_not_enable_figure_or_emphasis_special_handling(raw, url):
    page = extract_html_page(raw, url)
    assert page["images"][0]["alt"] == ALT[:1000]
    assert "<strong>.4.</strong>" not in page["markdown"]
