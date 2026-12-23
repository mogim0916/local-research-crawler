from local_crawler.extraction import extract_html_page


def test_heuristic_dates_do_not_become_source_dates_or_change_metadata_fallback():
    raw = b"""<!doctype html><html><head>
      <meta property="og:title" content="Field Notes | Example.org">
      <meta property="og:site_name" content="Example.org">
      <title>Fallback title</title>
    </head><body><article>
      <h1>Field Notes</h1><p class="author">Jane Doe</p>
      <p>Published on February 8, 2024. The experiment did not reproduce the 5.0% claim.</p>
      <section><h2>Evidence</h2>
      <p>The measurements were taken after a fixed observation interval, under identical conditions.
      These observations preserve each reported value and the published uncertainty interval.</p>
      <p>Separate source tables provide the measurements for the original and replication groups.
      The source paragraph records where to find the supporting table.</p>
      <p>Observed <code>x = 0.05</code>. See <a href="/report.pdf">source</a>.</p></section>
    </article></body></html>"""
    url = "https://example.org/2024/03/04/field-notes"

    result = extract_html_page(raw, url)

    assert result["title"] == "Field Notes"
    assert result["authors"] == ["Jane Doe"]
    assert result["published_at"] is None
    assert result["date_provenance"] is None
    assert result["publication_date_observations"] == []
    assert result["engine"] == "markdownify:generic"
    assert "## Evidence" in result["markdown"]
    assert "did not reproduce the 5.0% claim." in result["markdown"]
    assert "`x = 0.05`" in result["markdown"]
    assert "[source](https://example.org/report.pdf)" in result["markdown"]
