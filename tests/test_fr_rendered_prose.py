from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.source_federal_register import select_federal_register


URL = "https://www.federalregister.gov/documents/full_text/html/2024/12/11/2024-29038.html"
TICK = chr(96)


def _render(page):
    return html.fragment_fromstring(
        MarkdownIt("commonmark", {"html": True}).render(page["markdown"]), create_parent="main"
    )


def _report(body):
    return f'''<html><body><div class="preamble">{body}</div>
      <div class="end-matter"><p class="frdoc">[<a href="/d/2024-29038">FR Doc. 2024-29038</a>
        Filed 12-10-24; 8:45 am]</p></div></body></html>'''.encode()


def _order(*, order_target="14035", document="2024-29038", place="THE WHITE HOUSE,"):
    return f'''<html><body><p><a href="/executive-order/{order_target}">Executive Order 14035</a>
      of June 25, 2021</p><h1 id="h-1">Observed Executive Order Title</h1>
      <p id="p-1" data-page="34594">The agency will coordinate with
       <span class="printed-page-inline document-markup">(printed page 34595)</span>
       <span class="printed-page-details document-markup" id="page-34595"></span>

                        the provisions of <a href="/executive-order/13985">Executive Order 13985</a>.
      </p><div class="signature"><p class="signature-place">{place}</p>
        <p class="signature-date">June 25, 2021.</p></div>
      <div class="end-matter"><p class="frdoc">[<a href="/d/{document}">FR Doc. {document}</a>
        Filed 12-10-24; 8:45 am]</p></div></body></html>'''.encode()


def test_literal_quote_backticks_do_not_consume_real_regulatory_links_or_superscripts():
    raw = _report(rf'''<p>The {TICK}{TICK}first choice'' counts <sup>[<a href="#note-10">10</a>]</sup>
      before the {TICK}{TICK}next choice'' in <a href="https://example.org/cfr">this rule</a>.
      A literal backslash before a backtick: \{TICK}.</p>''')
    page = extract_html_page(raw, URL)
    rendered = _render(page)
    expected = (f"The {TICK}{TICK}first choice'' counts [10] before the {TICK}{TICK}next choice'' "
                rf"in this rule. A literal backslash before a backtick: \{TICK}.")
    assert " ".join(rendered.xpath("./p")[0].text_content().split()) == expected
    assert rendered.xpath(f'.//sup/a[@href="{URL}#note-10"]/text()') == ["10"]
    assert rendered.xpath('.//a[@href="https://example.org/cfr"]/text()') == ["this rule"]
    assert not rendered.xpath(".//code")


def test_footnote_number_renders_as_part_of_prose_instead_of_an_empty_list():
    raw = _report(f'''<div class="footnote" id="footnote-188-p1"><p>188.

      Source writes {TICK}first' and {TICK}second' near <a href="https://example.org/ref">a citation</a>.
      </p></div><ol><li>Legitimate ordered list item.</li></ol>''')
    rendered = _render(extract_html_page(raw, URL))
    ref = rendered.xpath('.//a[@href="https://example.org/ref"]')[0]
    assert " ".join(ref.getparent().text_content().split()) == (
        f"188. Source writes {TICK}first' and {TICK}second' near a citation."
    )
    assert len(rendered.xpath(".//ol")) == 1
    assert "Legitimate ordered list item." in rendered.xpath(".//ol")[0].text_content()
    assert not rendered.xpath(".//code")


def test_protected_code_math_dollars_tables_authority_and_omissions_keep_existing_semantics():
    raw = _report(rf'''<p class="authority">Authority: <a href="/regulation">12 U.S.C. 1</a>.</p>
      <p>Source text <code>echo {TICK}value{TICK}</code> and $25. Formula: \(x^2\).</p>
      <pre><code>  keep_indent()
  print("literal {TICK}")</code></pre>
      <div class="stars document-markup">* * * * *</div>
      <table><tr><th rowspan="2">Authority table</th><td>first row</td></tr>
        <tr><td>second row</td></tr></table>''')
    page = extract_html_page(raw, URL)
    rendered = _render(page)
    assert rendered.xpath('.//p/code')[0].text_content() == f"echo {TICK}value{TICK}"
    assert rendered.xpath('.//pre/code[not(@class)]')[0].text_content().startswith("  keep_indent()\n  print")
    assert "$25" in rendered.text_content() and r"\(x^2\)" in page["markdown"]
    assert "* * * * *" in rendered.text_content()
    assert rendered.xpath('.//a[@href="https://www.federalregister.gov/regulation"]/text()') == ["12 U.S.C. 1"]
    assert 'rowspan="2"' in rendered.xpath('.//pre/code[@class="language-html"]')[0].text_content()
    assert page["quality"]["authority_paragraphs"] == page["quality"]["preserved_tables"] == 1


def test_identity_matched_executive_order_uses_title_and_renders_indented_continuation_as_prose():
    page = extract_html_page(_order(), URL)
    assert page["engine"] == "markdownify:federal-register-document"
    assert page["title"] == "Observed Executive Order Title"
    assert page["published_at"] is None
    assert page["federal_register"]["filing_date_observations"][0]["value"] == "2024-12-10"
    rendered = _render(page)
    reference = rendered.xpath('.//a[@href="https://www.federalregister.gov/executive-order/13985"]')[0]
    paragraph = reference.xpath("ancestor::p[1]")[0]
    assert " ".join(paragraph.text_content().split()) == (
        "The agency will coordinate with the provisions of Executive Order 13985."
    )
    assert not rendered.xpath(".//code")


@pytest.mark.parametrize("kwargs", [
    {"order_target": "13985"},
    {"document": "2024-11111"},
    {"place": "An unsigned article of uncertain origin"},
])
def test_without_matching_order_and_document_markers_the_source_adapter_does_not_select(kwargs):
    root = html.document_fromstring(_order(**kwargs))
    assert select_federal_register(root, URL) is None
    assert select_federal_register(root, URL.replace("federalregister.gov", "federalregister.gov.example")) is None
