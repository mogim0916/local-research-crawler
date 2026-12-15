from copy import deepcopy
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler._html_markdown import _SourceMarkdownConverter
from local_crawler.source_kff_news import select_kff_news


URL = "https://kffhealthnews.org/health-care-costs/sample-story/"
HERO = "wp-block-kff-shared-article-hero"
BODY = "wp-block-kff-news-modern-news-content-container"
PARTNER = "wp-block-kff-shared-partner"
CAPTURES = Path(__file__).resolve().parents[1] / "data" / "research-expansion"


def _source(*, url=URL, heading="A Reported Story", body=None, hero="", body_class="single-post"):
    if body is None:
        story_path = urlsplit(URL).path
        body = f'''<p>First paragraph with <a href="/records/">source material</a>.</p>
          <aside class="wp-block-kff-shared-sidebar"><div class="{PARTNER}">
          <p class="{PARTNER}__content">This story also ran on <a href="https://example.org/story">Partner News</a>.
          It can be <a href="/republish{story_path}">republished for free</a>.</p></div>
          <p>Related fundraiser promotion.</p></aside>
          <div class="wp-block-kff-shared-newsletter"><p>Subscribe to our briefing.</p></div>
          <blockquote><p>Source quotation.</p></blockquote>
          <p>Final paragraph of the authored article.</p>'''
    return html.document_fromstring(f'''<html><head>
      <link rel="canonical" href="{url}"><meta property="og:type" content="article">
      <meta name="author" content="Unrelated Metadata Name">
    </head><body class="{body_class}"><header><h1>Site heading</h1></header>
      <main id="main"><div class="site-container">
      <div class="{HERO}"><div class="{HERO} header-first">
      <h1 class="{HERO}__title">{heading}</h1>{hero}</div></div>
      <div class="{BODY}">{body}</div>
      <aside><h2>Other story</h2><p>Unrelated story teaser.</p></aside>
      </div></main><footer>All Rights Reserved</footer>
    </body></html>''')


def _markdown(node):
    return _SourceMarkdownConverter(
        heading_style="ATX", bullets="-", wrap=False, keep_inline_images_in=["td"],
        table_infer_header=False,
    ).convert(html.tostring(node, encoding="unicode", with_tail=False)).strip()


def test_kff_body_is_separate_from_article_controls_and_preserves_source_observations():
    hero = f'''
      <h1 class="{HERO}__title">A Reported Story</h1>
      <p class="{HERO}__subheadline">The original deck.</p>
      <div class="{HERO}__byline-section">
        <div class="{HERO}__author">By <a href="/author/reporter/">Original Reporter</a>, Newsroom</div>
        <div class="{HERO}__author">By Staff Writer</div>
      </div>
      <div class="{HERO}__date">Nov. 30, 2026</div>
      <button id="cc-btn" onclick="window.location.href='/republish/health-care-costs/sample-story/'">
        Republish
      </button>
      <img class="{HERO}__featured-image" src="/hero.jpg" alt="Source illustration">
      <div class="{HERO}__image-caption">The caption. <span>(Illustrator/Getty Images)</span></div>'''
    root = _source(hero=hero)
    before = html.tostring(root)
    content, meta = select_kff_news(root, URL + "?utm_source=feed")
    assert html.tostring(root) == before
    assert meta["observed_title"] == "A Reported Story"
    assert meta["visible_subheadlines"] == ["The original deck."]
    assert meta["author_provenance"]["raw"] == ["By Original Reporter, Newsroom", "By Staff Writer"]
    assert meta["visible_authors"] == ["Original Reporter", "Staff Writer"]
    assert meta["visible_publication_date_observations"][0]["raw"] == "Nov. 30, 2026"
    observations = meta["republish_observations"]
    assert observations["hero_buttons"] == [
        {"label": "Republish", "href": "/republish/health-care-costs/sample-story/"}
    ]
    assert observations["partner_notes"][0]["links"][0] == {
        "label": "Partner News", "href": "https://example.org/story"
    }
    assert observations["partner_notes"][0]["same_article_republish_hrefs"] == [
        "/republish/health-care-costs/sample-story/"
    ]
    markdown = _markdown(content)
    assert "The caption. (Illustrator/Getty Images)" in markdown
    assert content.xpath("./figure/img/@alt") == ["Source illustration"]
    assert "[source material](/records/)" in markdown
    assert "> Source quotation." in markdown
    assert "Final paragraph of the authored article." in markdown
    for chrome in ("fundraiser", "Subscribe", "Partner News", "All Rights Reserved", "Other story"):
        assert chrome not in markdown


@pytest.mark.parametrize("path", [
    "/", "/stories/", "/stories/page/", "/topics/health/", "/tag/health/",
    "/author/reporter/", "/podcast-series/show/", "/republish/health-care-costs/sample-story/",
    "/republish/sample-story/", "/health-care-costs/sample-story/feed/",
])
def test_kff_archives_feeds_and_republish_pages_are_not_selected_even_with_article_markup(path):
    url = "https://kffhealthnews.org" + path
    assert select_kff_news(_source(url=url), url) is None


@pytest.mark.parametrize("url", [
    URL.replace("kffhealthnews.org", "kffhealthnews.org.example"),
    URL.replace("kffhealthnews.org", "sub.kffhealthnews.org"),
    URL.replace("kffhealthnews.org", "kffhealthnews.org:8443"),
    URL.replace("https", "http"),
])
def test_kff_template_is_limited_to_the_exact_publisher_hosts(url):
    assert select_kff_news(_source(url=url), url) is None


def test_kff_rejects_non_articles_and_canonical_mismatch():
    assert select_kff_news(_source(body_class="archive"), URL) is None
    assert select_kff_news(_source(url=URL.replace("sample-story", "other-story")), URL) is None
    assert select_kff_news(_source(url=URL.replace("kffhealthnews.org", "example.org")), URL) is None
    root = _source()
    root.xpath('//meta[@property="og:type"]')[0].set("content", "website")
    assert select_kff_news(root, URL) is None


def test_kff_requires_an_unambiguous_article_container_and_title():
    root = _source(hero=f'<h1 class="{HERO}__title">Conflicting headline</h1>')
    assert select_kff_news(root, URL) is None
    root = _source()
    body = root.xpath(f'//div[@class="{BODY}"]')[0]
    body.getparent().append(deepcopy(body))
    assert select_kff_news(root, URL) is None
    root = _source()
    body = root.xpath(f'//div[@class="{BODY}"]')[0]
    body.set("class", BODY + "-lookalike")
    assert select_kff_news(root, URL) is None


def test_kff_no_prose_audio_or_template_controls_are_not_articles():
    root = _source(body='''<iframe src="https://example.org/audio"></iframe>
       <div class="wp-block-kff-shared-newsletter"><p>Newsletter description.</p></div>
       <template><p>Hidden template content.</p></template>
       <form><p>Sign-up form instructions.</p></form>''')
    assert select_kff_news(root, URL) is None


def test_kff_missing_byline_and_date_stay_unknown_and_wrong_republish_paths_do_not_match():
    story_path = urlsplit(URL).path
    root = _source(
        hero='<button id="cc-btn" onclick="window.location.href=\'/republish/topic/other/\'">Republish</button>',
        body=f'''<p>Actual body paragraph.</p>
        <aside class="wp-block-kff-shared-sidebar"><div class="{PARTNER}">
        <p class="{PARTNER}__content">Partner copy.
        <a href="https://example.org/republish{story_path}">Wrong publisher</a>
        <a href="/republish{story_path}?next=other">Unexpected target query</a>
        <a href="/republish/topic/other/">Wrong article</a>
        </p></div></aside>''',
    )
    _, meta = select_kff_news(root, URL)
    assert meta["visible_authors"] == []
    assert meta["author_provenance"] is None
    assert meta["visible_publication_date_observations"] == []
    observations = meta["republish_observations"]
    assert observations["hero_buttons"] == []
    assert observations["partner_notes"][0]["same_article_republish_hrefs"] == []
    assert len(observations["partner_notes"][0]["links"]) == 3


@pytest.mark.parametrize(("record", "count", "authors", "visible_date"), [
    ("exp-e9686f6cd807096f772c", 47, ["Phil Galewitz"], "Nov. 25, 2026"),
    ("exp-b23c42e5575a6dc44d4e", 32, ["Darius Tahir"], "Nov. 30, 2026"),
    ("exp-1ded8987703ffca92ebc", 44, ["Elisabeth Rosenthal"], "Feb. 27, 2026"),
    ("exp-6b507df210d7bf4aa56e", 37, ["Tony Leys"], "Nov. 25, 2025"),
    ("exp-87e2724f61227bcca2b0", 52, ["Lauren Sausser"], "May 29, 2026"),
])
def test_saved_kff_capture_preserves_every_authored_paragraph_in_order(record, count, authors, visible_date):
    raw_path = CAPTURES / "raw" / f"{record}.html"
    if not raw_path.is_file():
        pytest.skip("Saved expansion capture is not installed.")
    evidence_path = (CAPTURES.parents[1] / "docs" / "research" / "expansion"
                     / "source-verification-batches" / "news-saved-original-guard-evidence-20261130.json")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    item = next(item for item in evidence["items"] if item["capture_id"] == record)
    raw = raw_path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == item["raw_sha256"]
    root = html.document_fromstring(raw.decode("utf-8"))
    original = json.loads((CAPTURES.parents[1] / item["page_path"]).read_text(encoding="utf-8"))
    assert len(original["markdown"]) == item["output_chars_observed"] < 300
    content, meta = select_kff_news(root, original["final_url"])
    assert meta["observed_title"] == original["title"]
    assert meta["visible_authors"] == original["authors"] == authors
    assert meta["visible_publication_date_observations"][0]["raw"] == visible_date
    assert meta["republish_observations"]["hero_buttons"]
    assert meta["republish_observations"]["partner_notes"][0]["same_article_republish_hrefs"]
    source_paragraphs = root.xpath(f'//main[@id="main"]//div[@class="{BODY}"]/p')
    actual_paragraphs = content.xpath("./p")
    assert len(source_paragraphs) == len(actual_paragraphs) == count
    assert [paragraph.text_content() for paragraph in actual_paragraphs] == [
        paragraph.text_content() for paragraph in source_paragraphs
    ]
    markdown = _markdown(content)
    assert len(markdown) > 7000
    rendered = html.fragment_fromstring(
        MarkdownIt("commonmark", {"html": True}).render(markdown), create_parent="article"
    )
    visible_paragraphs = iter(" ".join(node.text_content().split()) for node in rendered.xpath("./p"))
    for paragraph in source_paragraphs:
        expected = " ".join(paragraph.text_content().split())
        assert any(actual == expected for actual in visible_paragraphs)
    assert "Email Sign-Up" not in markdown
    assert "It can be [republished for free]" not in markdown
