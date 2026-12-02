from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.source_public_domain_review import select_essay_view


URL = "https://publicdomainreview.org/essay/sample-essay/"


def _page(*, identity=URL, labels=None, extra_meta=""):
    if labels is None:
        labels = '<p class="small-metadata-headline">Published</p><p class="date">March 8, 2011</p>'
    return f'''<html><head><meta property="og:url" content="{identity}">
        <meta name="author" content="Visible Writer">{extra_meta}</head><body>
        <img src="/navigation.jpg" alt="Navigation">
        <div class="essay-view" role="main">
            <div class="essay-header"><h1>Source Essay</h1><p class="byline">Visible Writer</p></div>
            <div class="essay-intro">{labels}</div>
            <div class="essay-body"><div class="essay__content">
                <p>The first substantial authored paragraph.</p>
                <div class="essay__image" id="img-1"><div class="essay__center-content">
                    <div class="essay__image__image"><img src="/artwork.jpg" alt=""></div>
                    <div class="essay__image__caption"><p>Image caption and
                        <a href="https://example.org/credit">credit</a>.</p></div>
                </div></div>
                <p>The final authored paragraph.</p>
            </div></div>
            <div class="essay-cta"><img src="/promotion.jpg" alt="Promotion"></div>
        </div>
        <footer><p class="date">January 1, 2025</p></footer>
        </body></html>'''.encode()


def test_pdr_generic_entrypoint_uses_the_observed_publication_day_and_article_caption():
    page = extract_html_page(_page(), URL + "?utm_source=test")
    assert page["engine"] == "markdownify:public-domain-review-essay"
    assert page["published_at"] == "2011-03-08"
    assert page["date_provenance"]["raw"] == "March 8, 2011"
    assert page["date_provenance"]["precision"] == "day"
    assert page["images"] == [{
        "src": "https://publicdomainreview.org/artwork.jpg",
        "alt": "", "caption": "Image caption and credit.",
    }]
    rendered = html.fragment_fromstring(
        MarkdownIt("commonmark").render(page["markdown"]), create_parent="article"
    )
    assert rendered.xpath('.//a[@href="https://example.org/credit"]/text()') == ["credit"]
    assert "Image caption and credit." in " ".join(rendered.text_content().split())
    assert "The first substantial authored paragraph." in page["markdown"]
    assert "The final authored paragraph." in page["markdown"]
    assert not page["updated_at"]


@pytest.mark.parametrize("url", [
    "https://publicdomainreview.org/essays/",
    "https://publicdomainreview.org/collection/sample-essay/",
    "https://publicdomainreview.org/essay/another-essay/",
    "https://publicdomainreview.org.example/essay/sample-essay/",
    "https://publicdomainreview.org:8443/essay/sample-essay/",
])
def test_wrong_page_type_host_or_essay_path_does_not_use_adapter(url):
    root = html.document_fromstring(_page())
    assert select_essay_view(root, url) is None
    assert extract_html_page(_page(), url)["published_at"] is None


@pytest.mark.parametrize("labels", [
    '<p class="date">March 8, 2011</p>',
    '<p class="small-metadata-headline">Updated</p><p class="date">March 8, 2011</p>',
    '<p class="small-metadata-headline">Published</p><p>Other text</p><p class="date">March 8, 2011</p>',
    '<p class="small-metadata-headline">Published</p><p hidden class="date">March 8, 2011</p>',
    '<p hidden class="small-metadata-headline">Published</p><p class="date">March 8, 2011</p>',
    '<p class="small-metadata-headline">Published</p><p class="date">February 30, 2011</p>',
])
def test_only_valid_visible_date_paired_with_the_published_label_counts(labels):
    result = extract_html_page(_page(labels=labels), URL)
    assert result["quality"]["adapter"] == "public-domain-review-essay"
    assert result["published_at"] is None


def test_conflicting_explicit_publication_dates_keep_both_observations():
    result = extract_html_page(_page(
        extra_meta='<meta property="article:published_time" content="2011-03-09T10:00:00+00:00">'
    ), URL)
    assert result["published_at"] is None
    assert result["publication_date_ambiguous"] is True
    assert [item["raw"] for item in result["publication_date_observations"]] == [
        "2011-03-09T10:00:00+00:00", "March 8, 2011"
    ]
