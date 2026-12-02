"""Synthetic source-shaped checks for SAPIENS article scoping and metadata."""

from lxml import html
import pytest

from local_crawler.source_sapiens import select_sapiens


URL = "https://www.sapiens.org/archaeology/synthetic-study/"


def article(*, authors="<a href='/authors/field-researcher/'>Field Researcher</a>",
            taxonomy=True, body="<p>A primary article paragraph.</p>"):
    tax = ("<div class='c-article-tax'><a href='/?article_type=essay'>Essay</a> / "
           "<a class='c-article-tax__kicker' href='/?kicker=field-notes'>Field Notes</a></div>"
           if taxonomy else "")
    return f"""<div class="c-article-content" data-article-content>
      <div class="c-article-notifications">Notification controls</div>
      <div class="p-header-article">{tax}
        <h1 class="p-header-article__title">A synthetic field study</h1>
        <div class="p-header-article__standfirst">A source standfirst.</div>
        <div class="p-header-article__author-date"><div class="c-article-author wysiwyg">
          <span>By</span>{authors}</div><div class="c-article-date">10 May 2024</div></div>
      </div>
      <div class="m-article-img-header"><figure class="c-image-video">
        <img src="/hero.jpg" alt="The source field site">
        <footer class="c-image-video__footer wysiwyg"><div class="c-media-caption">
          <p>The primary hero caption.</p></div><div class="c-media-credits"><p>Source Artist.</p></div>
        </footer></figure></div>
      <div class="c-modules">{body}</div>
      <div class="m-authors" data-module="authors"><img src="/portrait.jpg">
        <a href="/authors/unrelated/">Biography Name</a><p>Author biography outside article prose.</p></div>
      <div class="c-article-sticky-buttons"><button>Share</button><a href="/share">Share service</a></div>
    </div>"""


def document(content, *, metadata=True):
    head = ("<meta name='author' content='Stale Editor'>"
            '<script type="application/ld+json">'
            '{"@type":"NewsArticle","author":{"@type":"Person","name":"JSON Editor"}}'
            "</script>" if metadata else "")
    return html.document_fromstring(f"<html><head>{head}</head><body>{content}</body></html>")


def selected(root, url=URL):
    result = select_sapiens(root, url)
    assert result is not None
    return result


def test_visible_byline_metadata_conflicts_and_observed_genre_are_separate():
    root = document(article(authors=("<a href='/authors/field-researcher/'>Field Researcher</a>"
                                    "<a href='/authors/field-researcher/'>Field Researcher</a>")))
    _, metadata = selected(root)
    assert metadata["visible_authors"] == ["Field Researcher"]
    assert set(metadata["metadata_authors"]) == {"Stale Editor", "JSON Editor"}
    assert metadata["author_metadata_conflict"] is True
    assert metadata["author_provenance"]["source"]
    assert "c-article-author" in metadata["author_provenance"]["selector"]
    assert "Field Researcher" in metadata["author_provenance"]["raw"]
    assert metadata["observed_title"] == "A synthetic field study"
    assert metadata["title_provenance"]
    assert metadata["content_genre"] == "Essay"
    assert metadata["series"] == "Field Notes"
    assert metadata["genre_provenance"] and metadata["series_provenance"]


def test_only_article_body_hero_and_caption_credits_are_retained():
    root = document("<aside><img src='/sidebar.jpg'>Related outside story</aside>" + article())
    original = html.tostring(root)
    content, _ = selected(root)
    assert html.tostring(root) == original
    assert [image.get("src") for image in content.xpath(".//img")] == ["/hero.jpg"]
    assert "A primary article paragraph." in content.text_content()
    assert "A source standfirst." in content.text_content()
    for omitted in ("Notification controls", "Biography Name", "Author biography outside article prose.",
                    "Share service", "Related outside story"):
        assert omitted not in content.text_content()
    captions = content.xpath(".//figure/figcaption")
    assert len(captions) == 1
    assert "The primary hero caption." in captions[0].text_content()
    assert "Source Artist." in captions[0].text_content()
    assert not content.xpath(".//figure/footer")


def test_inline_map_caption_credits_and_mixed_article_markup_are_not_pruned():
    body = """<div class="m-wysiwyg"><div class="wysiwyg--rosart">
      <p>A &amp; B investigate <em>uncertain</em> evidence.</p>
      <blockquote><p>The same source quotation.</p></blockquote>
      <blockquote><p>The same source quotation.</p></blockquote>
      <figure class="c-image-video"><img src="/map.jpg" alt="Source map">
        <footer class="c-image-video__footer"><div class="c-media-caption"><p>A mapped region.</p></div>
        <div class="c-media-credits"><p>Field Researcher.</p></div></footer></figure>
      <table><tr><td rowspan="2">Category</td><td>One</td></tr><tr><td>Two</td></tr></table>
      <pre><code>if x &lt; y:\n    return x</code></pre>
    </div></div>"""
    content, _ = selected(document(article(body=body)))
    assert len(content.xpath(".//blockquote")) == 2
    assert content.text_content().count("The same source quotation.") == 2
    assert content.xpath(".//em")[0].text == "uncertain"
    assert "A & B investigate" in content.text_content()
    assert content.xpath(".//table//td[@rowspan='2']")[0].text == "Category"
    assert content.xpath(".//pre/code")[0].text == "if x < y:\n    return x"
    images = content.xpath(".//img")
    assert [image.get("src") for image in images] == ["/hero.jpg", "/map.jpg"]
    map_figure = images[1].getparent()
    assert "A mapped region." in map_figure.xpath("./figcaption")[0].text_content()
    assert "Field Researcher." in map_figure.xpath("./figcaption")[0].text_content()


def test_missing_visible_byline_and_taxonomy_remain_unknown():
    _, metadata = selected(document(article(authors="", taxonomy=False)))
    assert metadata["visible_authors"] == []
    assert metadata["metadata_authors"]
    assert metadata["author_metadata_conflict"] is False
    assert metadata["content_genre"] is None
    assert metadata["series"] is None


def test_matching_metadata_author_is_not_reported_as_conflict():
    root = document(article(), metadata=False)
    meta = html.Element("meta", name="author", content="Field Researcher")
    root.xpath("//head")[0].append(meta)
    _, metadata = selected(root)
    assert metadata["visible_authors"] == metadata["metadata_authors"] == ["Field Researcher"]
    assert metadata["author_metadata_conflict"] is False


@pytest.mark.parametrize("url", [
    "https://sapiens.org.example.com/archaeology/synthetic-study/",
    "https://example.org/archaeology/synthetic-study/",
    "https://www.sapiens.org/",
    "https://www.sapiens.org/about/",
])
def test_nonarticle_hosts_or_paths_do_not_enable_adapter(url):
    assert select_sapiens(document(article()), url) is None


def test_hidden_article_overlay_is_ignored_and_multiple_visible_articles_are_ambiguous():
    hidden = "<div aria-hidden='true'>" + article(authors="<a>Hidden Person</a>") + "</div>"
    content, metadata = selected(document(hidden + article()))
    assert metadata["visible_authors"] == ["Field Researcher"]
    assert "Hidden Person" not in content.text_content()
    assert select_sapiens(document(article() + article()), URL) is None


def test_article_wrapper_without_observed_header_title_is_not_selected():
    root = document("<div class='c-article-content' data-article-content><p>Generic marketing page.</p></div>")
    assert select_sapiens(root, URL) is None
