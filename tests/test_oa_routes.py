"""v0.4 W4-1: document links that answer with HTML, Anubis bot checks and Zenodo record pages.

Synthetic pages shaped like the live ones (www.erudit.org and zenodo.org, checked 2026-12-04).
"""

import pytest
from test_service import FakeFetcher

from local_crawler.config import Settings
from local_crawler.extraction import ExtractionError, extract_html_page
from local_crawler.scholarly_landing import assess_fulltext_body
from local_crawler.service import CrawlerService, _document_suffix, _failure_reason

PDF_URL = "https://journal.example/articles/42/article.pdf"
SECTIONS = "".join(f"<h2>{name}</h2><p>{'The argument is developed with care and examples. ' * 30}</p>"
                   for name in ("Introduction", "Methods", "Results", "Discussion", "References"))
ARTICLE = (f"<html><head><title>On reading slowly</title></head><body><article><h1>On reading slowly</h1>"
           f"{SECTIONS}</article></body></html>").encode()
ANUBIS = b"""<!doctype html><html lang="en"><head><title>Making sure you&#39;re not a bot!</title>
<link rel="stylesheet" href="/.within.website/x/xess/xess.min.css?cachebuster=v1.28.2">
<script id="anubis_version" type="application/json">"v1.28.2"</script>
<script id="anubis_challenge" type="application/json">{"rules":{"algorithm":"fast","difficulty":3}}</script>
</head><body id="top"><h1 id="title">Making sure you're not a bot!</h1><p id="status">Loading...</p>
<script type="module" src="/.within.website/x/cmd/anubis/static/js/main.mjs?cacheBuster=v1.28.2"></script>
</body></html>"""


def service(tmp_path, fetcher):
    return CrawlerService(Settings(db_path=tmp_path / "a.db"), fetcher=fetcher)


@pytest.mark.parametrize(("mime", "content", "expected"), [
    ("application/pdf", b"%PDF-1.7 ...", ".pdf"),
    ("application/octet-stream", b"%PDF-1.4 ...", ".pdf"),
    ("text/html; charset=utf-8", b"<!doctype html><html></html>", None),
    ("application/pdf", b"\xef\xbb\xbf  <!DOCTYPE html><html></html>", None),  # mislabeled HTML
    ("application/octet-stream", b"binary", ".pdf"),  # unchanged: the URL decides unknown bytes
])
def test_a_pdf_link_that_answers_with_html_is_not_parsed_as_a_pdf(mime, content, expected):
    assert _document_suffix(PDF_URL, mime, content) == expected


async def test_html_article_behind_a_pdf_link_is_read_as_html_and_says_so(tmp_path):
    fetcher = FakeFetcher()
    fetcher.add(PDF_URL, ARTICLE)
    page = await service(tmp_path, fetcher).scrape_url(PDF_URL)
    assert page["fallback"] == "html_instead_of_pdf"
    assert any("server returned an HTML page" in warning for warning in page["warnings"])
    assert "argument is developed" in page["markdown"]
    assert assess_fulltext_body(page)["accepted"] is True  # a real article body still counts


async def test_mislabeled_html_is_read_as_html(tmp_path):
    fetcher = FakeFetcher()
    fetcher.add(PDF_URL, ARTICLE, "application/pdf")
    page = await service(tmp_path, fetcher).scrape_url(PDF_URL)
    assert page["fallback"] == "html_instead_of_pdf" and page["title"] == "On reading slowly"


async def test_parse_document_explains_an_html_answer(tmp_path):
    fetcher = FakeFetcher()
    fetcher.add(PDF_URL, ARTICLE)
    with pytest.raises(ValueError, match="answered with an HTML page"):
        await service(tmp_path, fetcher).parse_document(PDF_URL)


async def test_anubis_check_is_reported_as_blocked_and_never_saved(tmp_path):
    with pytest.raises(ExtractionError, match="Anubis") as error:
        extract_html_page(ANUBIS, PDF_URL)
    assert _failure_reason(error.value) == "blocked"
    fetcher = FakeFetcher()
    fetcher.add(PDF_URL, ANUBIS)
    crawler = service(tmp_path, fetcher)
    with pytest.raises(ValueError, match="bot challenge"):
        await crawler.scrape_url(PDF_URL)
    assert crawler.archive.get(PDF_URL, 3600) is None
    challenge = {"markdown": "Making sure you're not a bot! Loading...", "engine": "trafilatura"}
    assert assess_fulltext_body(challenge)["reason"] == "bot_challenge_page"


# ------------------------------------------------------------------ Zenodo record pages

RECORD = "https://zenodo.org/records/6589778"
FILE = "/records/6589778/files/philosophy-2022-SI-1-17.pdf"


def zenodo(meta_pdf=f"https://zenodo.org{FILE}", listed=FILE, body=""):
    return f"""<html><head><title>Issues of harmony</title>
    <meta name="citation_title" content="Issues of harmony">
    <meta name="citation_author" content="A. Researcher">
    <meta name="citation_doi" content="10.5281/zenodo.6589778">
    <meta name="citation_pdf_url" content="{meta_pdf}"></head><body><main>
    <section id="record-title-section"><h1 id="record-title">Issues of harmony</h1></section>
    <section id="description"><h2 class="sr-only">Description</h2>
      <p>This article examines how material and spiritual production relate.</p></section>
    <section id="record-files"><h2>Files</h2><table id="file-list-table">
      <tr><td><a href="{listed}?download=1">philosophy-2022-SI-1-17.pdf</a></td></tr></table></section>
    {body}<section id="additional-details"><h2>Details</h2><p>Journal article, open access.</p></section>
    </main></body></html>""".encode()


def test_zenodo_record_offers_only_its_listed_pdf():
    page = extract_html_page(zenodo(), RECORD)
    landing = page["scholarly_landing"]
    assert landing["template"] == "zenodo_record" and page["content_scope"] == "abstract_metadata_or_references"
    assert landing["full_text_links"] == [f"https://zenodo.org{FILE}"]
    assert "material and spiritual production" in page["abstract"]
    assert extract_html_page(zenodo(meta_pdf="https://evil.example/x.pdf"), RECORD)[
        "scholarly_landing"]["full_text_links"] == []
    assert extract_html_page(zenodo(listed="/records/1/files/other.pdf"), RECORD)[
        "scholarly_landing"]["full_text_links"] == []
    article = extract_html_page(zenodo(body=f'<div itemprop="articleBody">{SECTIONS}</div>'), RECORD)
    assert "scholarly_landing" not in article
    assert "scholarly_landing" not in extract_html_page(zenodo(), RECORD + "?preview=1")
