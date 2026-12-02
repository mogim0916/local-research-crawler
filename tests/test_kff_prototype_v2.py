from html import escape

from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.source_kff_news import select_kff_news
from test_source_kff_news import URL, _source


def _extract(root, url=URL):
    return extract_html_page(html.tostring(root, encoding="utf-8"), url)


def test_adjacent_bold_runs_render_with_exact_words_spacing_and_child_links():
    root = _source(body="""<p><strong>The Problem: No Insuran</strong><strong>ce, Few Protections</strong></p>
      <p id="proof"><strong>Exact <a id="credit" href="/records/">source</a></strong><strong>
      with <em id="quotation">quoted words</em></strong><strong>.</strong> Remaining tail.</p>
      <p>Gap: <strong>First</strong> <strong>second</strong>.</p>
      <p><strong id="stable">Attributed</strong><strong> node</strong> intact.</p>""")
    before = html.tostring(root)
    selected, _ = select_kff_news(root, URL)
    assert html.tostring(root) == before
    assert selected.xpath('./p[@id="proof"]/strong/a[@id="credit"]/@href') == ["/records/"]
    assert selected.xpath('./p[@id="proof"]/strong/em[@id="quotation"]')
    assert selected.xpath('./p[last()]/strong[@id="stable"]')
    assert len(selected.xpath('./p[3]/strong')) == 2
    assert [p.text_content() for p in selected.xpath("./p")] == [
        p.text_content() for p in root.xpath('//main//div[contains(@class,"news-content-container")]/p')
    ]
    output = _extract(root)
    visible = html.fragment_fromstring(
        MarkdownIt("commonmark").render(output["markdown"]), create_parent="article"
    )
    assert visible.xpath("./p[1]/strong")[0].text_content() == "The Problem: No Insurance, Few Protections"
    assert " ".join(visible.xpath("./p[2]")[0].text_content().split()) == (
        "Exact source with quoted words. Remaining tail."
    )
    assert visible.xpath("./p[2]/strong/a/@href") == ["https://kffhealthnews.org/records/"]
    assert visible.xpath("./p[3]")[0].text_content() == "Gap: First second."


def test_exact_documentcloud_iframe_url_is_a_source_resource_only():
    attachment = "https://embed.documentcloud.org/documents/28927020-sample/?embed=1&embed=1&title=1"
    root = _source(body=f'''
      <p>Authored article.</p>
      <iframe src="{escape(attachment)}" srcdoc="Attachment placeholder"></iframe>
      <div><iframe src="{escape(attachment)}"></iframe></div>
      <aside class="wp-block-kff-shared-sidebar">
        <iframe src="https://embed.documentcloud.org/documents/900-chrome/"></iframe>
      </aside>
    ''')
    page = _extract(root)
    assert page["resources"] == [{
        "url": attachment, "label": "DocumentCloud embedded document (URL only)",
        "type": "document_embed", "source": "iframe@src", "provider": "DocumentCloud",
        "downloaded": False,
    }]
    assert page["resource_count"] == 1
    assert "<iframe" not in page["markdown"]
    assert "Attachment placeholder" not in page["markdown"]
    assert not _extract(root, "https://example.org/health-care-costs/sample-story/")["resources"]


@pytest.mark.parametrize("src", [
    "https://embed.documentcloud.org.example/documents/123-example/",
    "http://embed.documentcloud.org/documents/123-example/",
    "https://other@embed.documentcloud.org/documents/123-example/",
    "https://embed.documentcloud.org/collections/example/",
    "https://embed.documentcloud.org/documents/not-a-document-id/",
])
def test_unobserved_provider_host_or_document_path_does_not_become_a_document_resource(src):
    assert not _extract(_source(body=f'<p>Article prose.</p><iframe src="{src}"></iframe>'))["resources"]
