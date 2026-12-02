from lxml import html
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.source_sapiens import select_sapiens


URL = "https://www.sapiens.org/biology/example-column/"


def _source(*, canonical=URL, genre="Column", body=None, header_attributes=""):
    if body is None:
        body = '''<div class="c-modules"><p>Primary source body with
          <a href="/evidence.pdf">source evidence</a>.</p>
          <figure><img data-src="/field.jpg" alt="">
          <footer class="c-image-video__footer"><div class="c-media-caption"><p>Observed caption.</p></div>
          <div class="c-media-credits"><p>Source Person/<a href="https://example.net/photo">Credit</a></p></div>
          </footer></figure><p>Final authored paragraph.</p></div>'''
    return html.document_fromstring(f'''<html><head><link rel="canonical" href="{canonical}">
      <meta name="author" content="Sapiens">
      <meta property="article:published_time" content="2020-05-06T07:08:09+00:00">
      </head><body>
      <aside><a href="/navigation.pdf"><img src="/menu.jpg" alt="Link image"></a></aside>
      <div class="c-article-content" data-article-content>
        <div class="p-header-column" {header_attributes}><div class="c-article-tax">
          <a href="/?article_type=column">{genre}</a><a href="/?column=animalia" class="c-article-tax__kicker">Animalia</a>
        </div><h1 class="p-header-column__title">An Authored Column</h1>
        <div class="p-header-column__standfirst">The visible deck.</div></div>
        <div class="m-author-bio-header"><div class="m-author-bio-header__column">
          <div class="c-article-author">By <a href="/authors/visible">Visible Author</a></div>
          <div class="c-article-date">6 May 2020</div>
          <img src="/outside-avatar.jpg" alt="Author portrait">
          <p>Excluded author biography. <a href="/author-publication.pdf">Other work</a></p>
        </div></div>
        {body}
        <div class="m-related-articles"><p>Excluded recommendation.</p><img src="/related.jpg"></div>
      </div></body></html>''')


def test_visible_column_metadata_text_and_figure_are_scoped_to_the_active_document():
    root = _source()
    before = html.tostring(root)
    selected, source = select_sapiens(root, URL)
    assert html.tostring(root) == before
    assert selected.xpath(".//figcaption//a/@href") == ["https://example.net/photo"]
    assert source["observed_title"] == "An Authored Column"
    assert source["visible_authors"] == ["Visible Author"]
    assert source["metadata_authors"] == ["Sapiens"]
    result = extract_html_page(before, URL)
    assert result["engine"] == "markdownify:sapiens-article"
    assert result["title"] == "An Authored Column" and result["authors"] == ["Visible Author"]
    assert result["author_provenance"]["selector"] == ".m-author-bio-header .c-article-author a"
    assert result["author_metadata_conflict"] is True
    assert result["published_at"] == "2020-05-06T07:08:09+00:00"
    assert result["content_genre"] == "Column" and result["series"] == "Animalia"
    assert result["image_count"] == 1
    assert result["images"][0]["caption"] == "Observed caption. Source Person/Credit"
    assert result["images"][0]["src"] == "https://www.sapiens.org/field.jpg"
    assert [item["url"] for item in result["resources"]] == ["https://www.sapiens.org/evidence.pdf"]
    assert "The visible deck." in result["markdown"]
    assert "Final authored paragraph." in result["markdown"]
    assert "Source Person/[Credit](https://example.net/photo)" in result["markdown"]
    assert "Excluded" not in result["markdown"]


@pytest.mark.parametrize("url", [
    "https://www.sapiens.org/topics/biology/",
    "https://www.sapiens.org/biology/page/2/",
    "https://www.sapiens.org/biology/different-document/",
    "https://www.sapiens.org.example/biology/example-column/",
    "https://www.sapiens.org:8443/biology/example-column/",
])
def test_column_requires_exact_host_and_same_canonical_document(url):
    assert select_sapiens(_source(), url) is None


@pytest.mark.parametrize("kwargs", [
    {"canonical": "https://www.sapiens.org.example/biology/example-column/"},
    {"canonical": "https://www.sapiens.org/biology/example-column/?s=column"},
    {"genre": "Listing"},
    {"header_attributes": "hidden"},
    {"body": '<div class="c-modules"><figure><p>Figure-only teaser.</p></figure></div>'},
    {"body": '<div class="c-modules"><p>First body.</p></div><div class="c-modules"><p>Other body.</p></div>'},
])
def test_wrong_canonical_hidden_title_and_unqualified_column_body_are_rejected(kwargs):
    assert select_sapiens(_source(**kwargs), URL) is None
