"""Synthetic HTML byte, citation and acquisition identity regressions."""
from datetime import datetime, timezone
from hashlib import sha256
import gzip
import json

import httpx
import pytest

from local_crawler.browser import _encode_for_extraction
from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs
from local_crawler.extraction import extract_html_page
from local_crawler.html_encoding import decode_html as _decode_html
from local_crawler.html_visibility import HTML_VISIBILITY_REVISION
from local_crawler.html_encoding import HTML_ENCODING_HOLD
from local_crawler.html_tree import parse_html_tree
from local_crawler.markdown_source import markdown_alternates
from local_crawler.page_source import ParsedPage
from local_crawler.network import FetchResult, SafeFetcher, normalize_url
from local_crawler.service import CrawlerService
from local_crawler.site_navigation import embedded_documents, immediate_refresh
from local_crawler.universal_research import _extract_research_html

ROOT = "https://example.org/"
URL = ROOT + "measurements"
TARGET = "똠 “아님” １.２５%"
KR = '<meta charset="euc-kr">'
UTF = '<meta charset="UTF-8">'
MIME = 'text/html; charset="CP949"'


def source(text=TARGET, head="", *, extra=""):
    return (f'<html><head>{head}<style>.hush {{display:none}}</style><title>Survey report</title></head>'
            f'<body>{extra}<main><article><h1>Survey report</h1><p>Survey report observation {text} applies '
            'to the recorded sample. A second survey used a separate collection period.</p>'
            '<p>The report preserves the recorded measurements from the original field notes.</p>'
            '<p hidden>HIDDEN_TOKEN</p><p class="paywall">PRIVATE_TOKEN</p><p class="hush">CSS_TOKEN</p>'
            '</article></main></body></html>')


@pytest.mark.parametrize("codec,head,mime,chosen,basis", [
    ("cp949", KR, "", "cp949", "meta"),
    ("euc-kr", KR, "", "euc-kr", "meta"),
    ("cp949", '<META CHARSET=windows-949>', "", "cp949", "meta"),
    ("cp949", '<meta content="text/html; charset=EUC-KR" HTTP-EQUIV=Content-Type>', "", "cp949", "meta"),
    ("cp949", "", 'Application/XHTML+XML; other="a;b"; Charset = "ks_c_5601-1987"', "cp949", "http"),
    ("cp949", "", MIME, "cp949", "http"),
    ("cp949", KR, MIME, "cp949", "http"),
    ("utf-8", UTF, "", "utf-8", "meta"),
    ("utf-8", "", "", "utf-8", "valid byte sequence"),
    ("utf-8-sig", KR, MIME, "utf-8", "bom"),
    ("utf-16", UTF, MIME, "utf-16-le", "bom"),
])
def test_decoding_tree_and_visible_text_agree(codec, head, mime, chosen, basis):
    html = source(head=head)
    raw = html.encode(codec)
    decoded, info, warnings = _decode_html(raw, URL, mime)
    assert decoded == html
    assert (info["name"], info["source"], info["uncertain"]) == (chosen, basis, False)
    if basis == "bom":
        assert warnings and "bom_overrides_declaration" in info["issues"]
    assert TARGET in parse_html_tree(raw, URL, content_type=mime).text_content()
    for extract in (extract_html_page, _extract_research_html):
        page = extract(raw, URL, content_type=mime)
        assert TARGET in page["markdown"] and page["encoding"] == info
        assert "_TOKEN" not in json.dumps(page, ensure_ascii=False)


@pytest.mark.parametrize("fake", [
    "<!--" + UTF + "-->",
    "<script>const declaration = '" + UTF + "';</script>",
    '<style>p::before {content:\'<meta charset=UTF-8>\'}</style>',
    '<meta name="description" content="text/html; charset=utf-8">',
    '<meta http-equiv="refresh" content="text/html; charset=utf-8">',
    '<meta data-charset="utf-8">',
    "<title>" + UTF + "</title>",
    "<link data-msg='" + UTF + "'>",
    "<template>" + UTF + "</template>",
])
def test_only_genuine_head_declarations_decide(fake):
    raw = source(head=fake + KR).encode("cp949")
    text, info, warnings = _decode_html(raw, URL)
    assert TARGET in text and not warnings
    assert info["declarations"] == {"meta": "euc-kr"}


@pytest.mark.parametrize("head,extra", [
    ("<!--" + KR + "-->", ""), ("", KR), (" " * 20_000 + KR, ""),
    ("<script>let x='" + KR + "'</script>", ""), ("", ""),
])
def test_missing_declaration_cannot_be_satisfied_by_body_or_comment(head, extra):
    raw = source(head=head, extra=extra).encode("cp949")
    _, info, warnings = _decode_html(raw, URL)
    assert not info.get("declarations")
    assert info["uncertain"] and "unconfirmed_encoding" in info["issues"] and warnings


@pytest.mark.parametrize("mime", [
    "text/plain; charset=cp949", "text/html; xcharset=cp949",
    'text/html; note="x; charset=cp949"', "text/html; charset=cp949; charset=utf-8",
    "text/html; charset=cp949, text/html", "text/html; charset=cp949\r\nX-Test: v",
    "text/html; charset=cp949; bad", 'text/html; charset="cp949',
])
def test_unverified_http_label_does_not_override_utf8(mime):
    html = source("ª")
    text, info, _ = _decode_html(html.encode(), URL, mime)
    assert text == html and info["source"] != "http"


@pytest.mark.parametrize("label", ["unicode_escape", "utf-7", "rot13", "zlib", "base64", "bz2"])
def test_untrusted_labels_cannot_transform_literal_text_or_browser_dom(label):
    html = source(r"\u003cmark\u003e", f"<meta charset={label}>")
    text, info, warnings = _decode_html(html.encode(), URL, f"text/html; charset={label}")
    assert text == html and info["name"] == "utf-8"
    assert "invalid_declaration" in info["issues"] and warnings
    assert _encode_for_extraction(html) == html.encode()
    with pytest.raises(ValueError, match="unsupported_document_format"):
        extract_html_page(gzip.compress(html.encode()), URL)


def test_conflict_valid_utf8_and_bom_have_distinct_provenance():
    # Identical input C2 AA has two possible readings. No language heuristic can decide.
    raw = source("ª", KR).encode()
    assert raw == source("짧", KR).encode("cp949")
    text, info, warnings = _decode_html(raw, URL)
    assert "짧" in text and info["uncertain"] and "multiple_decodings" in info["issues"] and warnings
    text, info, warnings = _decode_html(raw, URL, "text/html; charset=utf-8")
    assert "ª" in text and info["uncertain"] and "conflicting_declarations" in info["issues"]
    text, info, warnings = _decode_html(b"\xef\xbb\xbf" + raw, URL, MIME)
    assert "ª" in text and info["source"] == "bom" and not info["uncertain"] and warnings
    clean = source("“没有增加” 1.25% 증가하지 않음", UTF)
    text, info, warnings = _decode_html(clean.encode(), URL, MIME)
    assert text == clean and "declaration_decode_failed" in info["issues"] and info["uncertain"]


def test_invalid_bom_payload_reports_replacement_and_blocks_automatic_quotation():
    raw = b"\xef\xbb\xbf" + source("bad").encode().replace(b"bad", b"\xff")
    text, info, warnings = _decode_html(raw, URL, MIME)
    assert "\ufffd" in text and info["uncertain"] and "replacement_character" in info["issues"]
    assert "replacement_decode" in info["issues"] and info["replacement_count"] == 1
    assert any("대체 문자" in warning for warning in warnings)
    assert extract_html_page(raw, URL, content_type=MIME)["quote_eligible"] is False
    _, literal, _ = _decode_html(source("\ufffd").encode("utf-8-sig"), URL)
    assert literal["replacement_count"] == 1 and "replacement_decode" not in literal["issues"]


def test_mime_only_navigation_and_alternate_urls_share_decoding():
    head = ('<meta http-equiv="refresh" content="0;url=/짧">'
            '<link rel="alternate" type="text/markdown" href="/짧.md">')
    raw = source("ASCII", head, extra='<iframe src="/짧.pdf"></iframe>').encode("cp949")
    assert immediate_refresh(raw, URL, content_type=MIME) == normalize_url(ROOT + "짧")
    assert embedded_documents(raw, URL, content_type=MIME)[0]["url"] == normalize_url(ROOT + "짧.pdf")
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(raw, URL, MIME)) == [normalize_url(ROOT + "짧.md")]


def test_hidden_and_access_restricted_html_do_not_supply_automatic_links():
    hidden = ('<div class="paywall"><iframe src="/PRIVATE.pdf"></iframe></div>'
              '<div hidden><iframe src="/HIDDEN.pdf"></iframe></div>'
              '<div class="hush"><iframe src="/CSS.pdf"></iframe></div>'
              '<div hidden><meta http-equiv="refresh" content="0;url=/restricted"></div>'
              '<iframe src="/공개.pdf"></iframe>')
    raw = source(extra=hidden).encode("cp949")
    page = extract_html_page(raw, URL, content_type=MIME)
    assert page["links"] == [normalize_url(ROOT + "공개.pdf")]
    assert embedded_documents(raw, URL, content_type=MIME)[0]["url"] == page["links"][0]
    assert len(embedded_documents(raw, URL, content_type=MIME)) == 1
    assert immediate_refresh(raw, URL, content_type=MIME) is None


def test_research_metadata_only_records_same_http_charset_and_visibility_revision():
    raw = ('<html><head><meta property="og:title" content="' + TARGET + '"></head></html>').encode("cp949")
    page = _extract_research_html(raw, URL, content_type=MIME)
    assert page["engine"] == "html-structured-metadata" and page["title"] == TARGET
    assert page["encoding"]["source"] == "http"
    assert page["quality"]["html_visibility_revision"] == HTML_VISIBILITY_REVISION


class Offline:
    def __init__(self, raw, mime):
        self.result, self.calls = FetchResult(URL, raw, mime, 200), []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        assert url == URL
        return self.result

    async def aclose(self):
        pass


def service(tmp_path, raw, mime):
    return CrawlerService(Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox"),
                          fetcher=Offline(raw, mime))


async def test_mime_only_research_and_archive_have_matching_hashes_and_offsets(tmp_path):
    raw = source().encode("cp949")
    crawler = service(tmp_path, raw, MIME)
    try:
        result = await crawler.research_web("Survey report", urls=[URL])
        archived = crawler.read_archive(URL)
        stored = crawler.archive.get_stored(URL, 10**12)
        assert crawler.originals.read(stored["original"]) == raw
        assert result["pages"][0]["raw_sha256"] == sha256(raw).hexdigest()
        assert result["pages"][0]["encoding"] == archived["encoding"] == stored["encoding"]
        assert archived["encoding"]["source"] == "http"
        assert TARGET in archived["markdown"] and "_TOKEN" not in json.dumps(result)
        for evidence in (result, await crawler.query_docs("Survey report", root_url=ROOT, urls=[URL])):
            assert evidence["sections"] and TARGET in str(evidence["sections"])
            for section in evidence["sections"]:
                start, end = section["char_range"]
                assert section["content_sha256"] == sha256(archived["markdown"].encode()).hexdigest()
                assert archived["markdown"][start:end] == section["text"]
        assert (await crawler.scrape_url(URL))["markdown"] == archived["markdown"]
        assert crawler.fetcher.calls == [URL]
    finally:
        await crawler.aclose()


async def test_only_final_response_charset_survives_redirect_with_robots_and_no_save(tmp_path):
    requests = []

    async def resolver(host, port):
        assert host == "example.org"
        return ["93.184.216.34"]

    def transport(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.path == "/measurements":
            return httpx.Response(302, headers={"Location": "/final", "Content-Type": "text/html; charset=utf-8"})
        assert request.url.path == "/final"
        return httpx.Response(200, headers={"Content-Type": "text/html; charset=euc-kr"},
                              content=source().encode("cp949"))

    fetcher = SafeFetcher(transport=httpx.MockTransport(transport), resolver=resolver, interval=0)
    crawler = CrawlerService(Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox"),
                             fetcher=fetcher)
    try:
        result = await crawler.research_web("Survey report", urls=[URL], save_to_archive=False)
        assert requests == ["/robots.txt", "/measurements", "/final"]
        assert result["pages"][0]["encoding"]["declarations"] == {"http": "euc-kr"}
        assert TARGET in str(result["sections"]) and "_TOKEN" not in json.dumps(result)
        assert crawler.archive.get_stored(URL, 3600) is None and not crawler.originals.root.exists()
    finally:
        await crawler.aclose()


@pytest.mark.parametrize("head,mime,text", [("", "text/html", TARGET), (UTF, MIME, TARGET), (KR, "text/html", "짧")])
async def test_uncertain_decoding_only_available_for_inspection(tmp_path, head, mime, text):
    crawler = service(tmp_path, source(text, head).encode("cp949"), mime)
    try:
        result = await crawler.research_web("Survey report", urls=[URL])
        docs = await crawler.query_docs("Survey report", root_url=ROOT, urls=[URL])
        assert not result["unverified_excerpts"]
        for evidence in (result, docs):
            assert not evidence["sections"] and HTML_ENCODING_HOLD in evidence["warnings"]
            page, = evidence["pages"]
            assert page["section_omission_reason"] == HTML_ENCODING_HOLD and not page["quote_eligible"]
        for page in (crawler.read_archive(URL), await crawler.scrape_url(URL)):
            assert page["encoding"]["uncertain"] and page["quote_eligible"] is False
            assert page["quote_omission_reason"] == HTML_ENCODING_HOLD and page["warnings"]
        hit, = crawler.search_archive("Survey report")
        assert hit["excerpt"] is None and hit["excerpt_omission_reason"] == HTML_ENCODING_HOLD
        assert crawler.fetcher.calls == [URL]
    finally:
        await crawler.aclose()


@pytest.mark.parametrize("matching,text", [(True, TARGET), (False, TARGET), (False, "짧")])
async def test_stale_replay_binds_mime_to_exact_acquisition_and_keeps_prior_text(tmp_path, matching, text):
    raw = source(text).encode("cp949")
    crawler = service(tmp_path, raw, MIME)
    try:
        stamp = datetime.now(timezone.utc)
        # Identical bytes, unrelated immutable sidecar and misleading convenience sidecar.
        ref = crawler.originals.save(raw, ".bin", url=ROOT, mime="text/html; charset=utf-8",
                                     fetched_at=stamp.timestamp())
        if matching:
            crawler.originals.save(raw, ".bin", url=URL, mime=MIME, fetched_at=stamp.timestamp())
        old = extract_html_page(source("ARCHIVED_TOKEN").encode(), URL)
        old.update(url=URL, final_url=URL, fetched_at=stamp.isoformat(), original=ref)
        old["quality"].update(html_visibility_revision="static-html-v4", source_reviewed=True)
        crawler.archive.save_capture(old, fetched_at=stamp.timestamp())
        before = crawler.read_archive(URL)
        fresh = await crawler.scrape_url(URL)
        assert fresh["quality"]["cache_source_revalidation"]["http_mime_verified"] is matching
        assert not fresh["quality"]["source_reviewed"]
        assert fresh["devdocs"]["content_sha256"] == sha256(fresh["markdown"].encode()).hexdigest()
        report = await crawler.research_web("Survey report", urls=[URL])
        if matching:
            assert TARGET in fresh["markdown"] and fresh["encoding"]["source"] == "http"
            assert TARGET in str(report["sections"]) and not report["pages"][0]["archive_saved"]
            assert "read_archive_hint" not in str(report["sections"])
        else:
            assert fresh["encoding"]["source"] != "http" and not fresh["quote_eligible"]
            assert not report["sections"] and not report["unverified_excerpts"]
        assert before["markdown"] == old["markdown"] and crawler.read_archive(URL) == before
        assert crawler.originals.read(ref) == raw and not crawler.fetcher.calls
    finally:
        await crawler.aclose()


async def test_stale_metadata_only_replay_uses_mime_and_preserves_observation_scope(tmp_path):
    raw = ('<html><head><meta property="og:title" content="' + TARGET + '"></head></html>').encode("cp949")
    crawler = service(tmp_path, raw, MIME)
    try:
        stamp = datetime.now(timezone.utc)
        ref = crawler.originals.save(raw, ".bin", url=URL, mime=MIME, fetched_at=stamp.timestamp())
        old = _extract_research_html(b'<html><head><meta property="og:title" content="Old"></head></html>', URL)
        old.update(final_url=URL, fetched_at=stamp.isoformat(), original=ref)
        old["quality"]["html_visibility_revision"] = "static-html-v4"
        crawler.archive.save_capture(old, fetched_at=stamp.timestamp())
        current = crawler.archive.get(URL, 3600)
        assert current["title"] == TARGET and current["encoding"]["source"] == "http"
        assert current["content_kind"] == "metadata_observation" and current["full_text"] is False
        assert current["quality"]["html_visibility_revision"] == HTML_VISIBILITY_REVISION
        assert crawler.read_archive(URL)["title"] == "Old" and not crawler.fetcher.calls
    finally:
        await crawler.aclose()


async def test_verified_png_locator_replays_original_http_charset(tmp_path):
    from test_visual_source import source as png_source

    raw = png_source().replace(b"Declared alt", TARGET.encode("cp949"))
    crawler = service(tmp_path, raw, MIME)
    try:
        result = await crawler.research_web("Image research", urls=[URL])
        image, = result["pages"][0]["embedded_images"]
        assert image["declared_alt"] == TARGET
        args = image["read_source_image_hint"]["arguments"]
        asset = await crawler.read_source_image(**args)
        assert asset.metadata["declared_alt"] == TARGET and not asset.metadata["pixels_delivered"]
        assert crawler.fetcher.calls == [URL]
    finally:
        await crawler.aclose()


async def test_injected_legacy_two_argument_reader_still_gets_raw_bytes():
    raw = source().encode("cp949")
    seen = []

    def extract(data, url):
        seen.append((data, url))
        return {"title": "Survey report", "markdown": "# Survey report\nSurvey report records."}

    docs = DevDocs(Offline(raw, MIME), extract_html=extract)
    await docs.query_docs("Survey report", root_url=ROOT, urls=[URL])
    assert seen == [(raw, URL)]


async def test_discovered_uncertain_preview_is_not_automatically_saved(tmp_path):
    crawler = service(tmp_path, source().encode("cp949"), "text/html")

    async def search(query, **options):
        return {"status": "ok", "results": [{"url": URL, "title": "Survey report",
                                             "snippet": "Survey report observation and measurements"}]}

    crawler.discovery.search = search
    try:
        result = await crawler.research_web("Survey report", sources=["web"])
        assert HTML_ENCODING_HOLD in result["warnings"] and not result["sections"]
        assert not result["pages"][0]["archive_saved"] and not result["unverified_excerpts"]
        assert crawler.archive.get_stored(URL, 3600) is None and not crawler.originals.root.exists()
        assert crawler.fetcher.calls == [URL]
    finally:
        await crawler.aclose()
