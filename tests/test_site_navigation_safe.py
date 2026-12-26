"""Navigation must share source decoding and fail closed on invalid HTML."""

import codecs
import gzip

from lxml import etree
import pytest

from local_crawler import html_tree, page_source
from local_crawler import service as service_module
from local_crawler.config import Settings
from local_crawler.html_tree import parse_decoded_html
from local_crawler.page_source import parse_html_tree
from local_crawler.network import FetchResult, normalize_url
from local_crawler.service import CrawlerService
from local_crawler.site_navigation import embedded_documents, immediate_refresh, navigation_links


ROOT = "https://admission.example.test/admission/"
REFRESH = '<meta http-equiv="refresh" content="0;url=/모집요강/안내.asp?year=2027">'
EMBED = '<iframe src="/pdfJS/web/viewer.html?file=/첨부/모집요강.pdf"></iframe>'
PROSE = "지원자는 모집요강의 전형별 지원 자격과 제출 서류를 확인해야 합니다. 똠 " * 5


def assert_korean_literal_targets(raw):
    assert navigation_links(raw, ROOT) == [{"url": normalize_url(ROOT + "../모집요강/안내.asp?year=2027"),
                                            "source": "meta_refresh"}]
    assert immediate_refresh(raw, ROOT) == normalize_url(ROOT + "../모집요강/안내.asp?year=2027")
    row, = embedded_documents(raw, ROOT)
    assert row["url"] == normalize_url(ROOT + "../첨부/모집요강.pdf")
    assert row["source"] == "pdfjs_literal_file"
    assert "ì" not in row["url"]


@pytest.mark.parametrize("raw", [b"", b"  \r\n\t", b"<!-- comment only -->", b"<!--", b"\x00"])
def test_empty_comment_only_or_nul_input_does_not_abort_navigation(raw):
    assert parse_html_tree(raw, ROOT) is None
    assert navigation_links(raw, ROOT) == []
    assert embedded_documents(raw, ROOT) == []
    assert immediate_refresh(raw, ROOT) is None


def test_parser_error_is_a_nonfatal_missing_tree(monkeypatch):
    def fail(*args, **kwargs):
        raise etree.ParserError("synthetic parser rejection")

    monkeypatch.setattr(html_tree.html, "document_fromstring", fail)
    assert parse_decoded_html("<html><body>text</body></html>") is None
    assert navigation_links(REFRESH.encode(), ROOT) == []
    assert embedded_documents(EMBED.encode(), ROOT) == []


def test_decoded_html_rejects_invalid_unicode_and_nul_without_replacement():
    assert parse_decoded_html("\ud800") is None
    assert parse_decoded_html("<html>\x00</html>") is None


def test_utf8_without_charset_preserves_literal_korean_navigation_and_pdfjs_values():
    raw = ("<html><head>" + REFRESH + "</head><body><p>" + PROSE + "</p>" + EMBED
           + "</body></html>").encode("utf-8")
    assert_korean_literal_targets(raw)


def test_cp949_with_legacy_meta_preserves_literal_korean_navigation_and_pdfjs_values():
    raw = ('<html><head><meta charset="euc-kr">' + REFRESH + "</head><body><p>" + PROSE
           + "</p>" + EMBED + "</body></html>").encode("cp949")
    assert_korean_literal_targets(raw)
    assert "똠" in parse_html_tree(raw, ROOT).text_content()


@pytest.mark.parametrize("bom,encoding", [(codecs.BOM_UTF32_BE, "utf-32-be"),
                                          (codecs.BOM_UTF32_LE, "utf-32-le"),
                                          (codecs.BOM_UTF16_BE, "utf-16-be"),
                                          (codecs.BOM_UTF16_LE, "utf-16-le")])
def test_bom_encoded_html_does_not_reach_lxml_as_nul_filled_bytes(bom, encoding):
    raw = bom + ("<html><head>" + REFRESH + "</head><body><p>" + PROSE + "</p>" + EMBED
                 + "</body></html>").encode(encoding)
    assert_korean_literal_targets(raw)


def test_xhtml_xml_encoding_declaration_does_not_reject_decoded_unicode():
    source = ('<?xml version="1.0" encoding="euc-kr"?>'
              '<html xmlns="http://www.w3.org/1999/xhtml"><head>' + REFRESH
              + '</head><body><!-- source comment --><object data="/첨부/모집요강.pdf"></object></body></html>')
    tree = parse_decoded_html(source)
    assert tree is not None
    assert tree.xpath("//object/@data") == ["/첨부/모집요강.pdf"]
    assert tree.xpath("//comment()") == []
    raw = source.encode("cp949")
    assert immediate_refresh(raw, ROOT) == normalize_url(ROOT + "../모집요강/안내.asp?year=2027")
    assert embedded_documents(raw, ROOT)[0]["url"] == normalize_url(ROOT + "../첨부/모집요강.pdf")


@pytest.mark.parametrize("raw", [gzip.compress(REFRESH.encode()), b"PK\x03\x04<html></html>",
                                b"%PDF-1.7" + REFRESH.encode(), b"\x89PNG\r\n\x1a\n",
                                b"\x00opaque", b"\x00\x00\xfe\xff\x00\x00\x00\x00"])
def test_opaque_or_compressed_data_is_rejected_before_source_decoder(monkeypatch, raw):
    def fail(*args, **kwargs):
        pytest.fail("binary data reached the HTML decoder")

    monkeypatch.setattr(page_source, "decode_html", fail)
    assert parse_html_tree(raw, ROOT) is None
    assert navigation_links(raw, ROOT) == []
    assert embedded_documents(raw, ROOT) == []


def test_literal_only_guards_and_same_origin_immediate_refresh_are_preserved():
    raw = (b'<meta http-equiv="refresh" content="0;url=https://other.example.test/guide">'
           b'<script>location.href="/guessed.pdf"</script>'
           b'<iframe src="/pdfJS/web/viewer.html?file=javascript:alert(1)"></iframe>'
           b'<iframe src="data:application/pdf;base64,AAA"></iframe>'
           b'<object data="file:///private/guide.pdf"></object>')
    assert immediate_refresh(raw, ROOT) is None
    assert embedded_documents(raw, ROOT) == []
    assert navigation_links(raw, ROOT) == [{"url": "https://other.example.test/guide", "source": "meta_refresh"}]
    assert immediate_refresh(b'<meta http-equiv="refresh" content="0;url=http://127.0.0.1/">', ROOT) is None


def test_delay_ambiguity_and_multiple_viewer_file_arguments_do_not_invent_targets():
    assert immediate_refresh(b'<meta http-equiv="refresh" content="2;url=/wait">', ROOT) is None
    assert immediate_refresh(b'<meta http-equiv="refresh" content="0;url=/one">'
                             b'<meta http-equiv="refresh" content="0;url=/two">', ROOT) is None
    assert embedded_documents(b'<iframe src="/pdfJS/web/viewer.html?file=/a.pdf&file=/b.pdf"></iframe>', ROOT) == []
    assert embedded_documents(b'<a href="javascript:download(1)">guide.pdf</a>', ROOT) == []


@pytest.mark.parametrize("raw", [b"", b"<!-- comment only -->"])
async def test_service_navigation_stage_reaches_its_extractor_on_empty_html(monkeypatch, tmp_path, raw):
    class Fetcher:
        async def fetch(self, url, **kwargs):
            return FetchResult(url, raw, "text/html", 200)

        async def aclose(self):
            pass

    seen = []

    def extractor(content, url):
        seen.append((content, url))
        return {"title": "Synthetic fallback", "markdown": "Extractor handled the empty input.",
                "engine": "synthetic", "published_at": None, "authors": [], "links": [], "warnings": []}

    monkeypatch.setattr(service_module, "_html_page", extractor)
    crawler = CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox"),
                             fetcher=Fetcher())
    try:
        result = await crawler.scrape_url(ROOT, mode="static", ttl_hours=0)
        assert seen == [(raw, ROOT)]
        assert result["engine"] == "synthetic"
    finally:
        await crawler.aclose()
