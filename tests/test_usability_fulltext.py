"""Full-text roles: long ancillary content must not turn a preview into an article."""

import pytest

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.scholarly_landing import assess_fulltext_body
from local_crawler.service import CrawlerService

from test_read_paper_candidates import Fetcher, html


URL = "https://www.nature.com/articles/nbt.3127"
NOTICE = "This is a preview of subscription content, access via your institution"
ABSTRACT = "We summarize a synthetic study; this short abstract is not the full article."


def nature_preview(*, extra="", notice=NOTICE):
    # Synthetic text in a reduced Nature DOM; no copied paper/caption passages.
    references = "".join(f"<li>Researcher {i}. A cited publication in another journal (2025).</li>"
                         for i in range(45))
    captions = "".join(f"<p>Supplementary Figure {i}. A synthetic caption describing a sample, "
                       "a comparison and additional controls supplied with the study.</p>"
                       for i in range(70))
    return f"""<html><head><meta charset="utf-8"><title>A synthetic research article</title>
      <meta name="citation_doi" content="10.1038/nbt.3127"><link rel="canonical" href="{URL}">
      </head><body><main data-track-component="article body"><article>
      <div class="c-article-header"><h1>A synthetic research article</h1></div>
      <div class="c-article-body">
        <section data-title="Abstract" aria-labelledby="Abs2"><div class="c-article-section">
          <h2 id="Abs2">Abstract</h2><div class="c-article-section__content"><p>{ABSTRACT}</p></div>
        </div></section>
        <div class="c-article-access-provider"><p data-test="institution-access-preview">{notice}</p></div>
        <h2 id="access-options">Access options</h2>
        <div data-test="entitlement-box-main">Access through your institution</div>
        <div id="lm-nature-buybox-content"><section>Subscribe to this journal</section></div>
        <nav class="c-access-options">Log in</nav>
        <div data-test="article-figures"><figure><figcaption>Figure 1: Synthetic figure.</figcaption></figure></div>
        <div data-test="article-recommendations">Similar content being viewed by others</div>
        <section aria-labelledby="content-related-subjects">Explore related subjects</section>
        {extra}
        <div><div id="MagazineFulltextArticleBodySuffix"><section data-title="References">
          <h2>References</h2><ol>{references}</ol></section></div>
          <section data-title="Integrated supplementary information">
          <h2>Integrated supplementary information</h2>{captions}</section>
          <section data-title="Supplementary information"><p>Additional material</p></section>
        </div>
      </div></article></main></body></html>""".encode()


@pytest.mark.parametrize("url", [URL, URL + "?error=cookies_not_supported&code=synthetic"])
def test_long_preview_with_references_and_supplement_captions_is_metadata(url):
    page = extract_html_page(nature_preview(), url)
    assert len(page["markdown"]) >= 8000  # The old long-body gate falsely accepted this.
    assert "Supplementary Figure 69" in page["markdown"]
    assert "Researcher 44" in page["markdown"]
    assert page["abstract"] == ABSTRACT
    landing = page["scholarly_landing"]
    assert landing["template"] == "nature_subscription_preview"
    assert {"Abstract", "References", "Integrated supplementary information"} <= set(landing["body_roles"])
    assert landing["full_text_links"] == []  # No unverified PDF URL is promoted.
    verdict = assess_fulltext_body(page)
    assert verdict["accepted"] is False and verdict["reviewable"] is False
    assert verdict["kind"] == "metadata_only"
    assert verdict["reason"] == "subscription_preview_without_article_body"


async def test_read_paper_does_not_report_the_preview_as_read(tmp_path):
    fetcher = Fetcher()
    fetcher.responses[URL] = html(URL, nature_preview())
    crawler = CrawlerService(Settings(db_path=tmp_path / "archive.db"), fetcher=fetcher)
    try:
        result = await crawler.read_paper(URL)
    finally:
        await crawler.aclose()
    assert result["status"] == "unavailable"
    assert result["document"] is None and result["body_presence"] == "not_read"
    assert result["attempts"][0]["status"] == "metadata_only"
    assert result["attempts"][0]["reason"] == "subscription_preview_without_article_body"


def argument_body():
    return "".join(f"<p>Argument {i}: The interpretation of a source requires contextual evidence. "
                   "The reader compares the author's claim with the surviving record and evaluates "
                   "an alternative account before drawing a provisional conclusion.</p>" for i in range(45))


@pytest.mark.parametrize("extra", [
    lambda: '<section data-title="Main"><h2>The surviving record</h2>' + argument_body() + '</section>',
    lambda: '<div>' + argument_body() + '</div>',
    lambda: '<div itemprop="articleBody">' + argument_body() + '</div>',
])
def test_preview_notice_does_not_hide_a_real_body_or_unrecognized_prose(extra):
    # Keep the buybox and notice: their presence is not evidence that no body exists.
    page = extract_html_page(nature_preview(extra=extra()), URL)
    assert "scholarly_landing" not in page
    assert "Argument 44" in page["markdown"]
    assert assess_fulltext_body(page)["accepted"] is True


@pytest.mark.parametrize("mutation", [
    lambda raw: raw.replace(b'content="10.1038/nbt.3127"', b'content="10.1038/unrelated"'),
    lambda raw: raw.replace(b'rel="canonical"', b'rel="alternate"'),
    lambda raw: raw.replace(b'data-test="institution-access-preview"', b'data-test="unrelated"'),
])
def test_template_requires_source_identity_and_the_actual_notice_role(mutation):
    assert "scholarly_landing" not in extract_html_page(mutation(nature_preview()), URL)


@pytest.mark.parametrize("quote_region", ["body", "references"])
def test_access_notice_quoted_in_a_long_normal_article_is_not_a_preview(quote_region):
    quote = f'<p>The publisher writes: "{NOTICE}".</p>'
    before = quote if quote_region == "body" else ""
    after = '<h2>References</h2>' + quote if quote_region == "references" else ""
    raw = (f'<html><head><title>Access and scholarly communication</title></head><body><article>'
           f'<h1>Access and scholarly communication</h1>{before}'
           f'{argument_body()}{after}</article></body></html>').encode()
    page = extract_html_page(raw, "https://journal.example/articles/access")
    assert "scholarly_landing" not in page
    assert assess_fulltext_body(page)["evidence"] == "html_long_body"


def test_long_normal_research_article_with_sections_remains_accepted():
    body = "".join(f"<section><h2>{heading}</h2>{argument_body()}</section>"
                   for heading in ("Introduction", "Methods", "Results", "Discussion"))
    page = extract_html_page(f"<html><body><article>{body}</article></body></html>".encode(),
                             "https://journal.example/articles/research")
    assert assess_fulltext_body(page)["evidence"] == "html_section_headings"


def test_short_unstructured_genuine_letter_keeps_the_existing_review_boundary():
    page = {"engine": "trafilatura", "markdown": "A letter with a documented argument. " * 100}
    verdict = assess_fulltext_body(page)
    assert verdict["accepted"] is False and verdict["reviewable"] is True
    assert verdict["reason"] == "insufficient_body_evidence"
