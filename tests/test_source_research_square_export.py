from hashlib import sha256
import json
from pathlib import Path
import re

from lxml import html
import pytest

from local_crawler import extraction
from local_crawler.source_research_square import select_research_square
from local_crawler.source_research_square_export import is_research_square_export, select_research_square_export


WORKSPACE = next(parent for parent in Path(__file__).resolve().parents if (parent / "pyproject.toml").is_file())
DATA = WORKSPACE / "data" / "research-expansion"
RUN = "20261130T122647Z"
HOST = "https://www.researchsquare.com"
EXACT = {
    "exp-06ac550eed3ee3b9fa3a": (10545020, 57, 2),
    "exp-35fb287a8f4ec40f4152": (1882225, 47, 0),
    "exp-6de30bf78380cb739946": (8250267, 13, 1),
}
ABSTRACT_ONLY = "exp-e186f308c3414c96a55f"
LEGACY_INTERACTIVE = "exp-b671ff6fa3f204cb1431"


def saved_raw(capture):
    path = DATA / "raw" / f"{capture}.html"
    if not path.is_file():
        pytest.skip("Saved expansion capture is not installed.")
    return path.read_bytes()


def read_html(raw):
    return html.document_fromstring(raw.decode("utf-8"))


def version_url(article_id):
    return f"{HOST}/article/rs-{article_id}/v1.html"


def legacy_proof():
    raw = saved_raw(LEGACY_INTERACTIVE)
    assert sha256(raw).hexdigest() == "83e0447e78fff6fc71e3948334cb2a7a334f367697a206989b82770eeb3aa5f6"
    return select_research_square(read_html(raw), version_url(3768).removesuffix(".html"))[1]


def test_legacy_export_route_remains_an_identity_hold_in_public_extraction():
    raw = saved_raw("exp-0f44d9998c3880f78536")
    page = extraction.extract_html_page(raw, version_url(3768))
    assert page["full_text"] is False and page["content_scope"] == "suspect_text_extraction"
    assert not page.get("identifiers") and not page.get("scholarly_landing", {}).get("full_text_links")


def words(text):
    text = re.sub(r"\]\([^\n)]*\)", "]", text)
    text = re.sub(r"</?(?:sup|sub|i|em|b|strong)(?:\s[^>]*)?>", "", text)
    return re.findall(r"[^\W_]+", text.casefold())


def rendered_references(markdown):
    refs = markdown.split("\n## References\n", 1)[1]
    return re.findall(r"^(\d+)\.\s+([^\n]+)", refs, flags=re.M)


@pytest.mark.parametrize("capture", EXACT)
def test_actual_reference_items_match_the_raw_order_and_visible_words(capture):
    article_id, count, tables = EXACT[capture]
    url = version_url(article_id)
    raw = saved_raw(capture)
    root = read_html(raw)
    proof = legacy_proof() if article_id == 3768 else None
    before = html.tostring(root)
    body, metadata = select_research_square_export(root, url, verified_interactive=proof)
    assert html.tostring(root) == before
    assert metadata["body_status"] == "rendered_article_sections"
    assert metadata["ordered_reference_count"] == count
    assert metadata["observed_publication_date"] is None
    assert metadata["visible_authors"] == []
    assert metadata["peer_reviewed"] is None

    source_item_nodes = root.xpath('//h2[normalize-space(.)="References"]/../..//ol/li')
    assert len(source_item_nodes) == count
    assert [node.text_content() for node in body.xpath('.//div[div/h2="References"]//ol/li')] == [
        node.text_content() for node in source_item_nodes
    ]
    page = extraction.extract_html_page(raw, url)
    markdown = page["markdown"]
    items = rendered_references(markdown)
    assert [int(number) for number, _ in items] == list(range(1, count + 1))
    # Compare the visible text directly, with no Markdown conversion of expected
    # source nodes. Exact ordinal matching catches omissions, repeats and swaps.
    assert [words(text) for _, text in items] == [words(node.text_content()) for node in source_item_nodes]
    assert page["quality"]["preserved_tables"] == tables
    assert "cloudflareinsights.com" not in markdown
    assert "DOI: " + metadata["observed_doi"] not in markdown
    old = DATA / "pages" / RUN / f"{capture}.json"
    if old.is_file():
        old_markdown = json.loads(old.read_text(encoding="utf-8"))["markdown"]
        assert not re.search(r"^#+ References\s*$", old_markdown, flags=re.M)
    # Source-originated main section headings and lead paragraphs still appear
    # before References. Skip source cells when choosing paragraph sentinels.
    last = 0
    tokens = " ".join(words(markdown.split("\n## References\n", 1)[0]))
    for source_section in root.xpath('//body/div[not(div/h2="References")]'):
        heading = " ".join(words(source_section[0].text_content()))
        last = tokens.index(heading, last) + len(heading)
        for p in source_section.xpath('.//p[not(ancestor::table)]'):
            lead = words(p.text_content())
            if len(lead) < 8:
                continue
            match = " ".join(lead[:8])
            last = tokens.index(match, last) + len(match)
            break


def test_abstract_only_export_keeps_identity_without_a_body_or_fabricated_pdf():
    raw = saved_raw(ABSTRACT_ONLY)
    content, metadata = select_research_square_export(read_html(raw), version_url(5132282))
    assert content is None
    assert metadata["observed_sections"][0]["heading"] == "Abstract"
    assert metadata["observed_doi"] == "10.21203/rs.3.rs-5132282/v1"
    assert metadata["body_status"] == "metadata_only"
    assert metadata["same_version_pdf_candidates"] == []


def test_legacy_doi_requires_same_version_route_and_title_in_interactive_proof():
    root = read_html(saved_raw("exp-0f44d9998c3880f78536"))
    url = version_url(3768)
    proof = legacy_proof()
    assert select_research_square_export(root, url) is None
    assert select_research_square_export(root, version_url(8250267), verified_interactive=proof) is None
    assert select_research_square_export(root, url, verified_interactive={
        **proof, "observed_title": "Different verified article",
    }) is None
    assert select_research_square_export(root, url.replace("/v1", "/v2"), verified_interactive=proof) is None


def test_standalone_export_scope_and_identity_guard_do_not_depend_on_saved_data():
    doi_href = "https://doi.org/10.21203/rs.3.rs-11/v2"
    url = f"{HOST}/article/rs-11/v2.html"

    def sample(href=doi_href, title="Offline export test", extra=""):
        return html.document_fromstring(f'''<html><head><title>{title}</title></head><body>
            <h1>Offline export test</h1><p>DOI: <a href="{href}">{doi_href}</a></p>
            <div><div><h2>Abstract</h2></div><div><p>Only an abstract.</p></div></div>{extra}
            <script>Body is supplied through this script only.</script></body></html>''')

    assert is_research_square_export(url)
    assert select_research_square_export(sample(), url)[0] is None
    assert select_research_square_export(sample(), url.replace("/v2", "/v1")) is None
    assert select_research_square_export(sample(), url.replace("rs-11", "rs-12")) is None
    assert select_research_square_export(sample(title="Mismatched title"), url) is None
    assert select_research_square_export(sample(href=doi_href + "?tag=untrusted"), url) is None
    assert select_research_square_export(sample(extra="<div><h1>Second article</h1></div>"), url) is None
    assert select_research_square_export(sample(extra="<p>Extraneous footer chrome.</p>"), url) is None
    for bad_url in (
        url.replace("https:", "http:"), url.replace(HOST, HOST + ".example"),
        url.removesuffix(".html"), url + "?v=2", url.replace(".com/", ".com:8443/"),
    ):
        assert not is_research_square_export(bad_url)
        assert select_research_square_export(sample(), bad_url) is None
