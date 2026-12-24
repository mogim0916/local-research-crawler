"""Automatic navigation and attachment observations must come from public markup."""
import json
from hashlib import sha256

import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import discover_docs
from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError
from local_crawler.markdown_source import markdown_alternates
from local_crawler.page_source import ParsedPage
from local_crawler.network import FetchResult, normalize_url
from local_crawler.service import CrawlerService
from local_crawler.site_navigation import embedded_documents, immediate_refresh, navigation_links


ROOT = "https://museum.example.org/guide/"
URL = ROOT + "fees"
CLAUSE = "“장학생은 1,500원을 부담하지 않는다.”"
BODY = f"<h1>Museum fees</h1><p>Museum fees and payment terms for the spring exhibition. {CLAUSE}</p>"
MARKERS = [
    "hidden", "inert", 'class="paywall"', 'class="login-required"', 'class="subscription-only"',
    "data-private", "data-auth-required", "data-requires-auth", 'data-paywall="locked"',
    'aria-hidden="true"', 'class="visually-hidden"', 'class="d-none"', 'data-state="closed"',
    'data-toggle-state="off"', 'style="visibility: hidden"', 'style="filter: blur(3px)"',
    'class="advertisement"', 'class="related-stories"', 'class="hush"',
]
ALTERNATE = '<link rel="alternate" type="text/markdown" href="private.md">'
REFRESH = '<meta http-equiv="refresh" content="0;url=private">'
EMBED = '<iframe src="private.pdf"></iframe>'
STYLE = "<style>.hush {display:none}</style>"
PRIVATE = (REFRESH + ALTERNATE + EMBED + '<a href="private.pdf">PRIVATE</a>'
           '<button onclick="downloadFile(7)">PRIVATE.pdf</button>'
           '<video src="private.mp4"><track src="private.vtt" label="PRIVATE"></video>')


def source(extra="", *, head="", title="Museum fees", body=BODY):
    return (f"<html><head>{STYLE}{head}<title>{title}</title></head><body>"
            f'<main><article><div itemprop="articleBody">{body}{extra}</div></article></main>'
            "</body></html>").encode()


def public_observations(raw):
    page = extract_html_page(raw, URL)
    return {key: page.get(key, []) for key in ("links", "resources", "unresolved_resources")}


@pytest.mark.parametrize("attrs", MARKERS)
def test_excluded_ancestors_cannot_supply_navigation_media_or_script_observations(attrs):
    raw = source(f'<div {attrs}><div>{PRIVATE}</div></div><a href="public.pdf">공개 요금표</a>')
    assert immediate_refresh(raw, URL) is None
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(raw, URL)) == []
    assert embedded_documents(raw, URL) == []
    result = public_observations(raw)
    assert result == {"links": [ROOT + "public.pdf"],
                      "resources": [{"url": ROOT + "public.pdf", "label": "공개 요금표", "type": "pdf"}],
                      "unresolved_resources": []}


@pytest.mark.parametrize("attrs", ["data-private", 'class="advertisement"', "hidden", 'aria-hidden="true"'])
def test_direct_exclusions_and_nested_labels_do_not_supply_attachment_hints(attrs):
    raw = source(f'<link {attrs} rel="alternate" type="text/markdown" href="private.md">'
                 f'<meta {attrs} http-equiv="refresh" content="0;url=private">'
                 f'<a {attrs} href="public.pdf">PRIVATE FIRST</a>'
                 f'<table><tr><td {attrs}>PRIVATE FEE</td><td>공개 요금표</td>'
                 f'<td><a href="public.pdf">PDF<!--PRIVATE--><span {attrs}>PRIVATE</span></a></td></tr></table>'
                 f'<a href="file?id=2">신청<span {attrs}>PRIVATE.pdf</span></a>'
                 f'<button onclick="downloadFile(8)">첨부<span {attrs}>PRIVATE</span> 파일</button>')
    assert immediate_refresh(raw, URL) is None
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(raw, URL)) == []
    result = public_observations(raw)
    assert "PRIVATE" not in json.dumps(result)
    assert result["links"] == [ROOT + "public.pdf", ROOT + "file?id=2"]
    row, = result["resources"]
    assert row["type"] == "pdf" and "공개 요금표" in row["label"]
    unresolved, = result["unresolved_resources"]
    assert unresolved["label"] == "첨부 파일"


def test_public_disclosure_navigation_false_markers_and_promotional_lookalikes_stay_available():
    raw = source('<nav><a href="index">목차</a></nav>'
                 '<div data-private="0" data-requires-auth="false" data-paywall="off" data-auth-required="False">'
                 '<details><summary>자료</summary><a href="fees.pdf">등록금 안내</a></details>'
                 '<div class="related-work"><a href="paper.pdf">추가 읽기</a></div>'
                 '<p id="ad"><a href="news">기록</a></p></div>'
                 '<div class="login-required"><a href="fees.pdf">PRIVATE</a></div>'
                 '<iframe src="public.pdf"></iframe>')
    observations = public_observations(raw)
    assert observations["links"] == [ROOT + suffix for suffix in ("index", "fees.pdf", "paper.pdf", "news", "public.pdf")]
    assert [r["url"] for r in observations["resources"]] == [ROOT + suffix for suffix in (
        "fees.pdf", "paper.pdf", "public.pdf")]
    assert "PRIVATE" not in json.dumps(observations)


def test_hidden_and_public_declarations_do_not_change_scope_or_unique_destination():
    raw = source(f'<div data-private>{PRIVATE}</div>'
                 '<div><meta http-equiv="refresh" content="0;url=public"></div>',
                 head='<link rel="alternate" type="text/markdown" href="guide.md">'
                      '<link rel="alternate" type="text/markdown" href="/other/guide.md">'
                      '<meta http-equiv="refresh" content="0;url=public">')
    assert immediate_refresh(raw, URL) == ROOT + "public"
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(raw, URL),
                               headers={"link": '<guide.md>; rel="alternate"; type="text/markdown"'}) == [ROOT + "guide.md"]
    assert immediate_refresh(source(REFRESH, head='<meta http-equiv="refresh" content="0;url=other">'), URL) is None


@pytest.mark.parametrize("body,title", [
    ('<form><input type="password"></form>', "Login"),
    ('<form id="challenge-form">Checking your browser</form>', "Just a moment..."),
    ("Nothing available", "Access denied"),
])
def test_interstitial_cannot_redirect_before_extraction_rejects_it(body, title):
    raw = source(PRIVATE, title=title, body=body)
    assert not navigation_links(raw, URL) and not embedded_documents(raw, URL)
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(raw, URL)) == []
    with pytest.raises(ExtractionError):
        extract_html_page(raw, URL)


def test_inline_login_form_does_not_supply_document_links():
    raw = source('<form><input type="password">' + PRIVATE + '</form>'
                 '<form name="board"><a href="notice.pdf">공개 요금표</a></form>')
    assert immediate_refresh(raw, URL) is None
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(raw, URL)) == []
    assert public_observations(raw)["links"] == [ROOT + "notice.pdf"]


@pytest.mark.parametrize("wrapper", ['class="advertisement"', 'data-state="closed"', 'class="d-none"'])
def test_excluded_link_titles_are_not_preserved_as_markdown_or_attachment_labels(wrapper):
    raw = (f'<html><head><title>Museum fees</title></head><body><main><article>{BODY}'
           f'<div {wrapper}><a href="private.pdf" title="PRIVATE TITLE">PRIVATE DOWNLOAD</a></div>'
           '<p>Public museum fee disclosure and payment guidance.</p></article></main></body></html>').encode()
    result = extract_html_page(raw, URL)
    assert CLAUSE in result["markdown"]
    assert "PRIVATE" not in result["markdown"] and "private.pdf" not in result["markdown"]
    assert not result["links"] and not result["resources"]


@pytest.mark.parametrize("wrapper", ['class="advertisement"', 'data-state="closed"', 'class="d-none"',
                                     'aria-hidden="true"', 'class="visually-hidden"'])
def test_public_anchor_keeps_public_words_without_the_excluded_label_fragment(wrapper):
    raw = (f'<html><head><title>Museum fees</title></head><body><main><article>{BODY}'
           f'<a href="fees.pdf">Public<span {wrapper}>PRIVATE DOWNLOAD</span>fee</a>'
           '<p>Public museum fee disclosure and payment guidance.</p></article></main></body></html>').encode()
    result = extract_html_page(raw, URL)
    assert "PRIVATE" not in result["markdown"]
    assert "Public fee" in result["markdown"]
    assert result["resources"] == [{"url": ROOT + "fees.pdf", "label": "Public fee", "type": "pdf"}]


class Offline:
    def __init__(self, raw):
        self.calls = []
        self.raw = raw

    async def fetch(self, url, **options):
        self.calls.append(url)
        assert options.get("respect_robots", True)
        if url in {ROOT, URL}:
            return FetchResult(url, self.raw, "text/html", 200)
        if url == ROOT + "guide.md":
            return FetchResult(url, b"# Museum fees\n\nMuseum fees for the spring exhibition.", "text/markdown", 200)
        raise AssertionError(f"Unexpected request to {url}")

    async def aclose(self):
        pass


@pytest.mark.parametrize("attrs", ["data-private", "data-auth-required", 'class="paywall"', 'data-state="closed"'])
async def test_private_sources_are_not_requested_or_substituted_for_the_public_capture(tmp_path, attrs):
    raw = source(f"<div {attrs}>{PRIVATE}</div>")
    fetcher = Offline(raw)
    crawler = CrawlerService(Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox",
                                      openai_web_search="off", decisions_api="off"), fetcher=fetcher)
    try:
        result = await crawler.research_web("Museum fees", urls=[URL])
        assert fetcher.calls == [URL] and result["sections"]
        assert CLAUSE in result["sections"][0]["text"]
        assert result["pages"][0]["raw_sha256"] == sha256(raw).hexdigest()
        stored = crawler.archive.get_stored(URL, 3600)
        assert crawler.originals.read(stored["original"]) == raw
        assert "PRIVATE" not in json.dumps(stored)
        page = await crawler.scrape_url(URL, mode="static", ttl_hours=0)
        assert page["final_url"] == URL and fetcher.calls == [URL, URL]
    finally:
        await crawler.aclose()


async def test_discovery_keeps_public_index_links_and_omits_nonpublic_rows():
    raw = source(f'<div data-requires-auth>{PRIVATE}<a href="private">Private index</a></div>'
                 '<nav><a href="fees.pdf">요금표<span data-private>PRIVATE</span></a>'
                 '<a href="/outside.pdf">Out of scope</a></nav>'
                 '<iframe src="public.pdf"></iframe>')
    fetcher = Offline(raw)
    mapped = await discover_docs(fetcher, ROOT, discovery={"llms_txt": [], "sitemap": [], "link_depth": 1})
    assert fetcher.calls == [ROOT]
    assert [r["url"] for r in mapped["entries"]] == [ROOT+"fees.pdf", ROOT+"public.pdf"]
    assert "PRIVATE" not in json.dumps(mapped)


async def test_public_alternate_still_fetched_once_with_a_restricted_sibling(tmp_path):
    raw = source(f'<div data-auth-required>{ALTERNATE}</div>',
                 head='<link rel="alternate" type="text/markdown" href="guide.md">')
    fetcher = Offline(raw)
    crawler = CrawlerService(Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox",
                                      openai_web_search="off", decisions_api="off"), fetcher=fetcher)
    try:
        result = await crawler.research_web("Museum fees", urls=[URL])
        assert fetcher.calls == [URL, normalize_url(ROOT + "guide.md")]
        assert result["sections"][0]["text"].startswith("# Museum fees")
        assert result["pages"][0]["representation"] == "markdown-source"
    finally:
        await crawler.aclose()


@pytest.mark.parametrize("attrs", ["", "data-private", 'class="paywall"'])
def test_scholarly_metadata_does_not_reinstate_a_restricted_download(attrs):
    url = "https://www.research.ed.ac.uk/en/publications/sample/"
    pdf = "https://www.research.ed.ac.uk/files/17/report.pdf"
    raw = (f'<html><head><title>Research report</title><meta name="citation_pdf_url" content="{pdf}"></head>'
           '<body><main id="page-content"><div class="publication-content">'
           '<div class="rendering_researchoutput_abstractportal"><div class="textblock">'
           'A brief abstract, the full article is a separate document.</div></div></div>'
           f'<div class="publication-sidebar"><div {attrs}><a class="document-link" href="{pdf}">'
           'Download</a></div></div></main></body></html>').encode()
    result = extract_html_page(raw, url)
    assert result["full_text"] is False
    assert result["scholarly_landing"]["full_text_links"] == ([] if attrs else [pdf])
    assert [r["url"] for r in result["resources"]] == ([] if attrs else [pdf])


@pytest.mark.parametrize("attrs", ["", "data-auth-required"])
def test_preprint_metadata_preserves_only_public_same_version_pdf_candidates(attrs):
    url = "https://www.researchsquare.com/article/rs-17/v1"
    pdf = url + ".pdf"
    raw = (f'<html><head><title>Research report</title><link rel="canonical" href="{url}">'
           '<meta name="citation_title" content="Research report">'
           '<meta name="citation_publication_date" content="2026-11-30">'
           '<meta name="citation_doi" content="10.21203/rs.3.rs-17/v1"></head>'
           '<body><div class="tw-max-w-reading"><h1>Research report</h1>'
           '<div class="tw-bg-gray-50 tw-py-3"><p>https://doi.org/10.21203/rs.3.rs-17/v1</p>'
           '<p>This is a preprint; peer review is pending.</p></div>'
           '<div class="tw-px-4"><div><button><div><div><p>Author</p></div></div></button></div></div>'
           f'<div {attrs}><a data-track-context="article pdf" data-track-label="rs-17" href="{pdf}">'
           'Download</a></div></div></body></html>').encode()
    result = extract_html_page(raw, url)
    assert result["full_text"] is False
    assert result["scholarly_landing"]["full_text_links"] == ([] if attrs else [pdf])
    assert [r["url"] for r in result["research_square"]["same_version_pdf_candidates"]] == ([] if attrs else [pdf])
