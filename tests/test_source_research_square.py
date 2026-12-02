from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from lxml import html
import pytest

from local_crawler import extraction
from local_crawler.source_research_square import is_research_square_version, select_research_square


WORKSPACE = next(parent for parent in Path(__file__).resolve().parents if (parent / "pyproject.toml").is_file())
DATA = WORKSPACE / "data" / "research-expansion"
TARGET = "exp-94ca841b31c8cce69fef"
URL = "https://www.researchsquare.com/article/rs-7633766/v1"
EXPECTED = [
    ("Abstract", 5), ("Introduction", 35), ("Research methodology", 30),
    ("Research findings", 18), ("Discussion and conclusion", 21), ("Declarations", 1),
    ("Resources", 18), ("Additional Declarations", 2),
]


def saved_raw(record):
    path = DATA / "raw" / f"{record}.html"
    if not path.is_file():
        pytest.skip("Saved expansion capture is not installed.")
    return path.read_bytes()


def normalized(text):
    return " ".join(text.split())


def prose_words(text):
    # Compare reader-visible text across literal Markdown styling, link URLs,
    # and markup while keeping word order and punctuation inside word tokens.
    text = re.sub(r"\]\([^\n)]*\)", "]", text)
    return re.findall(r"[^\W_]+", text.casefold())


prototype_page = extraction.extract_html_page


def test_saved_article_has_all_eight_panels_and_post_intro_text():
    raw = saved_raw(TARGET)
    assert hashlib.sha256(raw).hexdigest() == "e4d51d60986c69cfa1173163f34a829c600e31c4a56237fea6ceeb1da9c7c83d"
    root = html.document_fromstring(raw.decode("utf-8"))
    before = html.tostring(root)
    body, metadata = select_research_square(root, URL)
    assert html.tostring(root) == before
    assert metadata["observed_title"] == (
        "Comparison of Executive Functions and Cognitive Emotion Regulation "
        "in Patients with Depressive Disorder and Anxiety Disorders"
    )
    assert metadata["visible_authors"] == ["Maedeh Jahangiri", "Zahra Ghasemi", "Ali Fathi"]
    assert metadata["observed_publication_date"] == "2025-10-14"
    assert metadata["observed_doi"] == "10.21203/rs.3.rs-7633766/v1"
    assert metadata["peer_reviewed"] is False
    assert metadata["source_canonical_href"] == "'" + URL

    # On this frozen capture, h2 inside each accordion button is five levels
    # below its panel. The body's paragraphs are a separate child of that panel.
    assert [section[0].text for section in body] == [heading for heading, _ in EXPECTED]
    source_paragraphs = []
    for section, (heading, count) in zip(body, EXPECTED, strict=True):
        original = root.xpath("//h2[ancestor::button and normalize-space(.)=$heading]", heading=heading)
        assert len(original) == 1
        panel = original[0].xpath("../../../../..")[0]
        paragraph_nodes = panel[1].xpath(".//p")
        paragraphs = [normalized(p.text_content()) for p in paragraph_nodes]
        assert len(paragraphs) == count
        assert [normalized(p.text_content()) for p in section.xpath(".//p")] == paragraphs
        # Additional Declarations wraps a complete inner paragraph in another
        # p. That wrapper repeats its descendant's reader-visible text.
        source_paragraphs.append([
            text for node, text in zip(paragraph_nodes, paragraphs, strict=True)
            if not any(normalized(inner.text_content()) == text for inner in node.xpath(".//p"))
        ])

    markdown = prototype_page(raw, URL)["markdown"]
    page_path = DATA / "pages" / "20261130T122647Z" / f"{TARGET}.json"
    if page_path.is_file():
        old = json.loads(page_path.read_text(encoding="utf-8"))["markdown"]
        assert len(old) == 7698
        assert "The significance level of the tests was considered to be 0.05" not in old
    assert 25000 < len(markdown) < 30000
    panels = re.split(r"^## (.+)$", markdown, flags=re.M)
    assert panels[1::2] == [heading for heading, _ in EXPECTED]
    # Independent visible-text check, with no conversion of expected HTML.
    for render, paragraphs in zip(panels[2::2], source_paragraphs, strict=True):
        tokens = " " + " ".join(prose_words(render)) + " "
        offset = 0
        for paragraph in paragraphs:
            expected = " ".join(prose_words(paragraph))
            if expected:
                offset = tokens.index(" " + expected + " ", offset) + len(expected) + 1
    anchors = [
        "Type and design of research",
        "Beck Depression Inventory (BDI-II) - Beck 1996",
        "The significance level of the tests was considered to be 0.05",
        "Descriptive statistics",
        "Comparison results of cognitive emotion regulation",
        "The depressed group scored better on positive strategies",
        "The findings of this study revealed a significant difference",
        "Given the poorer performance of anxiety patients",
        "Studying the role of mediating variables such as resilience",
        "Ethics approval and consent to participate",
        "Abutalebi M, Mousavi M, and Hosseini A",
        "Montazeri M, Rostami M, Ahmadi S.",
        "Wang, L., et al. (2018). Executive function and emotion regulation",
        "The authors declare no competing interests.",
    ]
    source_words = " ".join(prose_words(markdown))
    offset = 0
    for anchor in anchors:
        value = " ".join(prose_words(anchor))
        offset = source_words.index(value, offset) + len(value)
    for chrome in ("Download PDF", "Sign in", "Terms of Use", "You are reading this latest preprint version"):
        assert chrome not in markdown


def test_actual_legacy_doi_article_keeps_source_figures_tables_and_references():
    raw = saved_raw("exp-b671ff6fa3f204cb1431")
    url = "https://www.researchsquare.com/article/rs-3768/v1"
    root = html.document_fromstring(raw.decode("utf-8"))
    body, metadata = select_research_square(root, url)
    assert metadata["observed_doi"] == "10.21203/rs.2.13050/v1"
    assert "Published" in metadata["visible_publication_status"]
    assert metadata["peer_reviewed"] is False
    original = root.xpath('//button//img[contains(@src,"%2Ffigure_")]')
    figures = body.xpath('.//section[h2="Figures"]//img')
    assert len(figures) == len(original) == 3
    assert [(img.get("src"), img.get("srcset"), img.get("alt")) for img in figures] == [
        (img.get("src"), img.get("srcset"), img.get("alt")) for img in original
    ]
    assert len(body.xpath(".//table")) == 3
    assert len(body.xpath('.//section[h2="References"]//ol/li')) > 30
    markdown = prototype_page(raw, url)["markdown"]
    assert all(f"[Figure {i}]" in markdown or f"\nFigure {i}\n" in markdown for i in (1, 2, 3))
    assert markdown.count("<table") == 3
    assert "## References" in markdown


def test_actual_abstract_only_has_exact_captured_pdf_navigation_without_a_body():
    raw = saved_raw("exp-0b183fa8bc23a0062a42")
    root = html.document_fromstring(raw.decode("utf-8"))
    url = "https://www.researchsquare.com/article/rs-5132282/v1"
    body, metadata = select_research_square(root, url)
    assert body is None
    assert metadata["body_status"] == "metadata_only"
    assert metadata["missing_rendered_sections"] == ["Full Text"]
    assert metadata["same_version_pdf_candidates"] == [{
        "url": url + ".pdf?c=1727165347000",
        "raw_href": url + ".pdf?c=1727165347000",
        "version": "v1",
    }]
    for link in root.xpath('//a[@data-track-context="article pdf"]'):
        link.set("href", "/article/rs-5132282/v2.pdf")
    assert select_research_square(root, url)[1]["same_version_pdf_candidates"] == []


def test_inline_figure_digest_stays_queryable_without_embedding_source_bytes():
    root = html.document_fromstring(saved_raw("exp-253f9eda5e17d7ffb20d").decode("utf-8"))
    body, metadata = select_research_square(root, "https://www.researchsquare.com/article/rs-1882225/v1")
    raw_sources = root.xpath('//img[starts-with(@src,"data:image/png")]/@src')
    assert len(metadata["inline_image_sources"]) == 1
    assert metadata["inline_image_sources"][0]["source_sha256"] in {
        hashlib.sha256(src.encode()).hexdigest() for src in raw_sources
    }
    assert metadata["inline_image_sources"][0]["media_type"] == "image/png"
    assert not body.xpath('//img[starts-with(@src,"data:")]')


@pytest.mark.parametrize("request_url", [
    URL.replace("/v1", "/v2"), URL + ".html", URL + ".pdf", URL + "?other=work",
    URL.replace("www.researchsquare.com", "www.researchsquare.com.evil.example"),
    URL.replace("https://", "http://"), URL.replace(".com/", ".com:8443/"),
    URL.replace("www.", "someone@www."),
])
def test_rejects_out_of_scope_requested_routes_or_wrong_version(request_url):
    root = html.document_fromstring(saved_raw(TARGET).decode("utf-8"))
    assert is_research_square_version(request_url) == request_url.endswith("/v2")
    assert select_research_square(root, request_url) is None


@pytest.mark.parametrize(("xpath", "attribute", "value"), [
    ("//link[@rel='canonical']", "href", URL.replace("/v1", "/v2")),
    ("//link[@rel='canonical']", "href", "'" + URL.replace("researchsquare.com", "example.org")),
    ("//meta[@name='citation_doi']", "content", "10.21203/rs.3.rs-7633766/v2"),
    ("//meta[@name='citation_doi']", "content", "10.21203/rs.3.rs-5160013/v1"),
    ("//meta[@name='citation_title']", "content", "Different article title"),
    ("//meta[@name='citation_publication_date']", "content", "2025-02-30"),
])
def test_rejects_conflicting_publisher_identity(xpath, attribute, value):
    root = html.document_fromstring(saved_raw(TARGET).decode("utf-8"))
    root.xpath(xpath)[0].set(attribute, value)
    assert select_research_square(root, URL) is None


def test_duplicate_article_columns_and_missing_rendered_panel():
    raw = saved_raw(TARGET)
    root = html.document_fromstring(raw.decode("utf-8"))
    article = root.xpath("//div[.//h1 and contains(@class,'tw-max-w-reading')]")[0]
    article.getparent().append(deepcopy(article))
    assert select_research_square(root, URL) is None

    root = html.document_fromstring(raw.decode("utf-8"))
    methodology = root.xpath('//h2[normalize-space(.)="Research methodology"]')[0].xpath("../../../../..")[0]
    methodology[1].drop_tree()
    fake = html.fromstring('<script type="application/json">{"html":"Recovered hidden text"}</script>')
    methodology.append(fake)
    body, metadata = select_research_square(root, URL)
    assert body is None
    assert metadata["missing_rendered_sections"] == ["Research methodology"]


def test_independent_fixture_preserves_caption_citation_and_excludes_script_and_chrome():
    def panel(label, content):
        return f'<div><div><button><h2>{label}</h2></button></div><div class="tw-pb-1">{content}</div></div>'

    methods = ("Each run used the same input file and logged its checksum before transformation. "
               "After each run, a second operator inspected the validation output.")
    results = ("The final log describes three completed runs and identifies one input requiring manual review. "
               "The authors retained the original input for a separate validation run.")
    panels = "".join((
        panel("Abstract", "<p>Short description of validation workflow.</p>"),
        panel("Methods", f"<p>{methods}</p><template><p>Hidden template injection.</p></template>"),
        panel("Results", f"<p>{results}</p><script>Unauthored source fragment</script>"),
        panel("Figures", '<button><img src="/saved-source-figure.svg" alt="Status plot">'
              "<p>Figure 1. A source caption.</p></button><button>See all articles</button>"),
        panel("References", '<ol><li>One reference with <a href="/author-notes">authored notes</a>.</li></ol>'),
    ))
    root = html.document_fromstring(f'''<html><head>
      <link rel="canonical" href="{URL}">
      <meta name="citation_title" content="Synthetic source shape">
      <meta name="citation_publication_date" content="2025-01-02">
      <meta name="citation_doi" content="10.21203/rs.3.rs-7633766/v1">
    </head><body>
      <div class="tw-max-w-reading">Unrelated status sidebar</div>
      <div class="tw-max-w-reading">
        <div><h1>Synthetic source shape</h1></div>
        <div class="tw-px-4"><div><button><div><div><p>Synthetic Author</p></div></div></button></div></div>
        <div class="tw-py-3 tw-bg-gray-50"><p>This is a preprint; it has not been peer reviewed by a journal.</p>
          <p>https://doi.org/10.21203/rs.3.rs-7633766/v1</p></div>
        {panels}
      </div><footer>Unrelated publisher footer</footer>
    </body></html>''')
    body, metadata = select_research_square(root, URL)
    assert metadata["body_status"] == "rendered_article_sections"
    assert metadata["visible_authors"] == ["Synthetic Author"]
    assert metadata["same_version_pdf_candidates"] == []
    assert body.xpath(".//img/@src") == ["/saved-source-figure.svg"]
    assert body.xpath(".//ol/li/a/@href") == ["/author-notes"]
    assert "Figure 1. A source caption." in body.text_content()
    assert methods in body.text_content()
    assert results in body.text_content()
    assert not body.xpath(".//script|.//template|.//button|.//footer")
    assert all(noise not in body.text_content() for noise in (
        "Hidden template injection", "Unauthored source fragment", "See all articles", "Unrelated status sidebar",
    ))
