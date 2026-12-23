import pytest
from lxml import html
from markdown_it import MarkdownIt

from local_crawler import extraction
from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError
from local_crawler.source_public_web_html import PageSelection


NEWS_URL = "https://www.yna.co.kr/view/AKR20250101001100005"
GALLERY_URL = "https://gall.dcinside.com/mgallery/board/view/?id=synthetic&no=1"
HISTORY_URL = "https://biographycompass.com/history/synthetic-record"


def _source(body, head="<title>Site title fallback</title>"):
    return f"<!doctype html><html><head>{head}</head><body>{body}</body></html>".encode()


def _rendered(result):
    rendered = MarkdownIt("commonmark").enable("table").render(result["markdown"])
    return html.fragment_fromstring(rendered, create_parent="div")


@pytest.mark.parametrize("summary_first", [True, False])
def test_yonhap_prefers_marked_story_regardless_of_article_order(summary_first):
    summary = '<article class="story-summary"><p>Auto-generated preview only.</p></article>'
    story = '''<article id="articleWrap"><div class="story-news article">
      <div class="writer-zone01"><p>By Mina Park</p></div>
      <h2>Observed values</h2><p>The result did not exceed 0.025.</p>
      <blockquote><p>“No change was measured,” the observer said.</p></blockquote>
      <aside class="aside-box004"><p>Advertisement placeholder</p></aside>
      <p>See <a href="/article-notes">source notes</a>.</p></div>
      <div class="empathy-zone"><p>Reaction buttons</p></div>
      </article> text outside the article'''
    body = summary + story if summary_first else story + summary
    head = '''<title>Expected article title</title><meta name="author" content="Mina Park">
      <meta property="article:published_time" content="2025-01-01T03:00:00+09:00">'''
    result = extract_html_page(_source(body, head), NEWS_URL)
    output = _rendered(result)
    assert result["quality"]["adapter"] == "yonhap-news-article"
    assert result["title"] == "Expected article title"
    assert result["authors"] == ["Mina Park"]
    assert result["published_at"] == "2025-01-01T03:00:00+09:00"
    assert result["date_provenance"]["source"] == "meta:article:published_time"
    assert output.xpath("./h2/text()") == ["Observed values"]
    assert "By Mina Park" in output.text_content()
    assert "The result did not exceed 0.025." in output.text_content()
    assert output.xpath("string(./blockquote/p)").strip() == "“No change was measured,” the observer said."
    assert output.xpath('.//a[text()="source notes"]/@href') == ["https://www.yna.co.kr/article-notes"]
    assert all(marker not in result["markdown"] for marker in (
        "Auto-generated preview", "Advertisement placeholder", "Reaction buttons", "outside the article",
    ))


def test_yonhap_summary_is_limited_when_author_article_did_not_render():
    raw = _source('''<article><p>Unrelated navigation story.</p></article>
      <article id="articleWrap"><div class="story-news article">
      <p hidden>Hidden placeholder</p><p class="txt-copyright">Copyright notice</p></div></article>
      <article class="story-summary"><p>This preview was automatically generated.</p></article>''')
    result = extract_html_page(raw, NEWS_URL)
    assert result["full_text"] is False
    assert result["content_scope"] == "article_summary"
    assert result["quality"]["status"] == "needs_review"
    assert _rendered(result).xpath("string(./p)").strip() == "This preview was automatically generated."


def test_dcinside_keeps_visible_subject_and_author_post_only():
    raw = _source('''<main><article><p>Gallery chrome</p></article><article>
      <div class="view_content_wrap"><header><h3 class="title ub-word">
      <span class="title_headtext">[Category]</span><span class="title_subject">Observed subject</span>
      <span class="title_device">Posted in app</span></h3></header>
      <div class="gallview_contents"><div class="write_div">
      <p>The observed answer was −0.25, not +0.25.</p><p><a href="/report.pdf">Source</a>
      <a href="jAvascript:alert(1)">Invalid link</a><script>hiddenScriptMarker()</script></p></div>
      Hidden sibling marker</div></div><div class="comment_wrap"><p>Reader comment marker</p></div>
      </article></main>''')
    result = extract_html_page(raw, GALLERY_URL)
    output = _rendered(result)
    assert result["title"] == "Observed subject"
    assert result["title_provenance"] == "div.view_content_wrap h3.title > span.title_subject"
    assert output.xpath("./h3/text()") == ["Observed subject"]
    assert "The observed answer was −0.25, not +0.25." in output.text_content()
    assert output.xpath(".//a/@href") == ["https://gall.dcinside.com/report.pdf"]
    assert all(marker not in result["markdown"] for marker in (
        "Gallery chrome", "Category", "Posted in app", "Hidden sibling", "Reader comment", "hiddenScriptMarker",
    ))


@pytest.mark.parametrize("bad_body", [
    '<div class="related_post"><p>Unrelated fallback</p></div>',
    '<div class="write_div_extra"><p>Unrelated fallback</p></div>',
    '<div class="write_div"><p hidden>Unrelated fallback</p></div>',
    '<div class="write_div">Unrelated fallback</div><div class="write_div">Another post</div>',
])
def test_dcinside_missing_or_ambiguous_post_is_limited(bad_body):
    raw = _source(f'''<article><p>Unrelated gallery chrome.</p></article><div class="view_content_wrap">
      <header><h3 class="title">Observed subject</h3></header>{bad_body}</div>''')
    result = extract_html_page(raw, GALLERY_URL)
    assert result["full_text"] is False
    assert result["content_scope"] == "suspect_text_extraction"
    assert result["markdown"] == ""
    assert result["quality"]["status"] == "needs_review"


def test_new_dom_adapters_do_not_bypass_interstitial_guard():
    raw = _source('''<div id="challenge-form"><div class="view_content_wrap"><header>
      <h3 class="title">Fake gallery item</h3></header>
      <div class="write_div">Fake body</div></div></div>''', "<title>Just a moment</title>")
    with pytest.raises(ExtractionError, match="bot challenge"):
        extract_html_page(raw, GALLERY_URL)
    assert extract_html_page(_source("<p>Independent site.</p>"),
                             "https://gall.dcinside.com.example.org/board/view/")["quality"]["adapter"] == "generic"


def test_history_caption_headers_list_and_references_remain_structural():
    raw = _source('''<main><article><p>Selected articles menu</p></article>
      <article class="history-article"><h2>Observed data</h2>
      <table><caption>Observed values</caption><thead><tr><th scope="col">Date</th>
      <th scope="col">Result</th><th scope="col">Evidence</th></tr></thead><tbody>
      <tr><th scope="row" rowspan="2">2004</th><td colspan="2">Not −0.25</td></tr>
      <tr><td>0.25</td><td><a href="/record">Record</a></td></tr></tbody></table>
      <h2>Timeline</h2><ol class="history-event-list">
      <li><time datetime="2004">2004</time><div><h3>First event</h3><p>Not replicated.</p></div></li>
      <li><time datetime="2006">2006</time><div><h3>Second event</h3><p>Result: 5%.</p></div></li></ol>
      <p class="section-citations">Sources for this section: <a href="#source-1">[1]</a></p>
      <ol><li id="source-1"><a href="/references">Reference listing</a></li></ol></article></main>''')
    result = extract_html_page(raw, HISTORY_URL)
    output = _rendered(result)
    assert result["quality"]["adapter"] == "biography-compass-history"
    assert "Selected articles menu" not in result["markdown"]
    assert output.xpath("./table/caption/text()") == ["Observed values"]
    assert output.xpath("./table/thead/tr/th/text()") == ["Date", "Result", "Evidence"]
    assert output.xpath("./table/thead/tr/th/@scope") == ["col", "col", "col"]
    assert output.xpath("./table/tbody/tr/th/@rowspan") == ["2"]
    assert output.xpath("./table/tbody/tr/td/@colspan") == ["2"]
    assert output.xpath(".//ol[1]/li/p[1]/text()") == ["2004", "2006"]
    assert output.xpath(".//ol[1]/li/h3/text()") == ["First event", "Second event"]
    assert output.xpath(".//ol[1]/li/p[2]/text()") == ["Not replicated.", "Result: 5%."]
    assert output.xpath('.//a[text()="[1]"]/@href') == [HISTORY_URL + "#source-1"]
    assert output.xpath('.//a[text()="Reference listing"]/@href') == ["https://biographycompass.com/references"]


def test_history_malformed_nested_table_keeps_roles_without_active_markup():
    raw = _source('''<article class="history-article"><h2>Nested observations</h2>
      <table onclick="run()"><caption>Outer data</caption><thead><tr><th>Column
      <tbody><tr><td><table><caption>Inner data</caption><tr><th scope=row>Known
      <td colspan=2>0.005<a href="javascript:run()">Invalid source</a>
      <object data="/unsafe-object">active marker</object></table></table></article>''')
    result = extract_html_page(raw, HISTORY_URL)
    output = _rendered(result)
    assert output.xpath(".//table/caption/text()") == ["Outer data", "Inner data"]
    assert output.xpath(".//th[@scope='row']/text()") == ["Known\n      "]
    assert output.xpath(".//td/@colspan") == ["2"]
    assert "0.005" in output.text_content()
    assert all(marker not in result["markdown"] for marker in ("onclick", "javascript:", "unsafe-object"))


def test_dcinside_uses_heading_provenance_when_subject_span_is_absent():
    raw = _source("""<div class="view_content_wrap"><header>
      <h3 class="title">Visible heading</h3></header>
      <div class="write_div"><p>Original post.</p></div></div>""")
    result = extract_html_page(raw, GALLERY_URL)

    assert result["title"] == "Visible heading"
    assert result["title_provenance"] == "div.view_content_wrap h3.title"
    assert _rendered(result).xpath("./h3/text()") == ["Visible heading"]


@pytest.mark.parametrize("provenance", [None, "article > h1"])
def test_public_web_titles_only_emit_provenance_provided_by_the_adapter(monkeypatch, provenance):
    content = html.fragment_fromstring("<article><h1>Observed heading</h1><p>Original body.</p></article>")
    if provenance is None:
        selection = PageSelection(content, "future-adapter", "Observed heading", "article_summary")
    else:
        selection = PageSelection(content, "future-adapter", "Observed heading", "article_summary",
                                  title_provenance=provenance)
    monkeypatch.setattr(extraction, "select_public_web_html", lambda root, url: selection)

    result = extract_html_page(_source("<article><p>Original body.</p></article>"), "https://example.test/article")

    assert result["title"] == "Observed heading"
    assert result["content_scope"] == "article_summary"
    if provenance is None:
        assert "title_provenance" not in result
    else:
        assert result["title_provenance"] == provenance
