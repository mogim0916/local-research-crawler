from local_crawler.extraction import extract_html_page


ARTICLE_TEXT = "The city did not change the 18% estimate after auditing the baseline measurements."
SECOND_PARAGRAPH = "The archived report shows how the estimates varied each month."


def test_news_uses_explicit_article_body_over_first_teaser():
    html = f"""
    <html><head><title>Synthetic news report</title></head><body>
      <article><h2>Other coverage</h2><p>This sidebar links to a different article.</p></article>
      <main itemscope itemtype="https://schema.org/NewsArticle">
        <h1>Synthetic news report</h1>
        <section itemprop="articleBody">
          <p>{ARTICLE_TEXT}</p><p>{SECOND_PARAGRAPH}</p>
        </section>
      </main>
    </body></html>
    """
    text = extract_html_page(html.encode("utf-8"), "https://news.example/story")["markdown"]
    assert ARTICLE_TEXT in text and SECOND_PARAGRAPH in text
    assert "different article" not in text


def test_news_removes_structural_promos_and_preserves_matching_body_words():
    html = f"""
    <html><head><title>Synthetic news report</title><meta property="og:type" content="article"></head>
      <body><article><h1>Synthetic news report</h1>
        <p>{ARTICLE_TEXT}</p>
        <div class="newsletter-signup"><p>Subscribe to the newsletter for a daily bulletin.
          Our editors send a separate digest with useful updates every weekday.</p></div>
        <p>The newsletter was named in a footnote as a historical source.</p>
        <p>{SECOND_PARAGRAPH}</p>
      </article></body>
    </html>
    """
    text = extract_html_page(html.encode("utf-8"), "https://news.example/story")["markdown"]
    assert ARTICLE_TEXT in text and SECOND_PARAGRAPH in text
    assert "newsletter was named in a footnote" in text
    assert "Our editors send a separate digest" not in text
