"""Synthetic byte-to-parser routing regressions; no live network or archive."""
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from local_crawler.config import Settings
from local_crawler.document_types import document_suffix, reject_unsupported_binary
from local_crawler.documents import PDF_QUOTE_HOLD, DocumentParseError, parse_document_bytes
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf
from scripts.generate_synthetic_epub import make_epub
from test_hwpx import make_hwpx

ROOT = "https://public.example.org/guide/"


def large_epub(count, *, late_compressed_marker=False):
    base = make_epub(chapters=1)
    with ZipFile(BytesIO(base)) as archive:
        base_count = len(archive.infolist())
    content = make_epub(chapters=1, extra={f"OPS/assets/{i}.txt": b"fixture"
                                         for i in range(count - base_count)})
    if late_compressed_marker:
        output = BytesIO()
        with ZipFile(BytesIO(content)) as source, ZipFile(output, "w") as target:
            for entry in source.infolist():
                if entry.filename != "mimetype":
                    target.writestr(entry, source.read(entry))
            target.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_DEFLATED)
        content = output.getvalue()
    return content


def custom_root_hwpx():
    with ZipFile(BytesIO(make_hwpx())) as archive:
        opf = archive.read("Contents/content.hpf").replace(b'Contents/section0.xml', b'section0.xml')
    container = ('<container><rootfiles><rootfile full-path="Contents/book.hpf" '
                 'media-type="application/hwpml-package+xml"/></rootfiles></container>')
    return make_hwpx(extra={"META-INF/container.xml": container, "Contents/book.hpf": opf},
                     omit={"Contents/content.hpf"})


@pytest.mark.parametrize("count", [2000, 2001, 10000])
@pytest.mark.parametrize("late", [False, True])
def test_epub_parser_and_router_share_supported_entry_budget(count, late):
    content = large_epub(count, late_compressed_marker=late)
    assert parse_document_bytes(content, ".epub")["chapter_count"] == 1
    assert document_suffix(ROOT + "download", "text/html", content) == ".epub"
    assert reject_unsupported_binary(content, "text/html") is None


def test_epub_over_parser_entry_budget_is_rejected_before_zip_allocation(monkeypatch):
    import local_crawler.document_types as formats

    content = large_epub(10001)
    with pytest.raises(DocumentParseError, match="too many ZIP entries"):
        parse_document_bytes(content, ".epub")

    def unexpected_allocation(*args, **kwargs):
        raise AssertionError("ZIP metadata allocation must stay bounded")

    monkeypatch.setattr(formats, "ZipFile", unexpected_allocation)
    assert document_suffix(ROOT + "download", "application/epub+zip", content) is None
    with pytest.raises(ValueError, match="unsupported_document_format:zip"):
        reject_unsupported_binary(content, "application/epub+zip")


def test_unsupported_zip_inside_allocation_budget_is_still_unsupported(monkeypatch):
    import local_crawler.document_types as formats

    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for index in range(2001):
            archive.writestr(f"assets/{index}.txt", b"fixture")
    content = output.getvalue()
    allocated_counts = []

    def bounded_allocation(*args, **kwargs):
        archive = ZipFile(*args, **kwargs)
        allocated_counts.append(len(archive.infolist()))
        return archive

    monkeypatch.setattr(formats, "ZipFile", bounded_allocation)
    assert document_suffix(ROOT + "fake.epub", "application/epub+zip", content) is None
    with pytest.raises(ValueError, match="unsupported_document_format:zip"):
        reject_unsupported_binary(content, "application/epub+zip")
    assert allocated_counts == [2001, 2001]


def test_central_directory_byte_budget_precedes_zip_allocation(monkeypatch):
    import local_crawler.document_types as formats

    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("mimetype", b"application/epub+zip")
        for index in range(34):
            archive.writestr(f"{index:02d}" + "a" * 63998, b"fixture")

    def unexpected_allocation(*args, **kwargs):
        raise AssertionError("Central-directory bytes must be capped before ZipInfo allocation")

    monkeypatch.setattr(formats, "ZipFile", unexpected_allocation)
    assert document_suffix(ROOT + "book.epub", "application/epub+zip", output.getvalue()) is None


@pytest.mark.parametrize("kind", ["docx", "hwpx"])
@pytest.mark.parametrize("count", [2001, 10_000, 10_001])
def test_router_and_package_reader_share_one_entry_budget(kind, count):
    if kind == "hwpx":
        content = make_hwpx(extra={f"Contents/assets/{i}.txt": b"fixture" for i in range(count - 3)})
    else:
        output = BytesIO()
        with ZipFile(output, "w") as archive:
            archive.writestr("[Content_Types].xml", b"placeholder")
            archive.writestr("word/document.xml", b"placeholder")
            for index in range(count - 2):
                archive.writestr(f"word/assets/{index}.txt", b"fixture")
        content = output.getvalue()
    with ZipFile(BytesIO(content)) as archive:
        assert len(archive.infolist()) == count
    assert document_suffix(ROOT + "download", "text/html", content) == ("." + kind if count <= 10_000 else None)
    if count > 10_000:
        with pytest.raises(DocumentParseError, match="entries"):
            parse_document_bytes(content, "." + kind)
    elif kind == "hwpx":
        assert "지원할 수 없다" in parse_document_bytes(content, ".hwpx")["markdown"]


def test_hwpx_container_root_is_a_routing_hint_and_parser_validates_it():
    content = custom_root_hwpx()
    assert "지원할 수 없다" in parse_document_bytes(content, ".hwpx")["markdown"]
    assert document_suffix(ROOT + "download", "text/html", content) == ".hwpx"
    assert reject_unsupported_binary(content, "text/html") is None


@pytest.mark.parametrize("prefix", [b" \t\r\n", b"\xef\xbb\xbf", b" \n\xef\xbb\xbf\t "])
def test_pdf_leading_space_and_bom_match_parser_without_mime_hint(prefix):
    content = prefix + make_text_pdf(1, lambda _: "Original PDF 1.25 NOT 12.5")
    assert "NOT 12.5" in parse_document_bytes(content, ".pdf")["markdown"]
    assert document_suffix(ROOT + "download", "text/html", content) == ".pdf"
    assert reject_unsupported_binary(content, "text/html") is None


@pytest.mark.parametrize("body", [b"<html><body>%PDF-1.7 example</body></html>",
                                 b"Report text explains %PDF-1.7 headers.",
                                 b" " * 1024 + b"%PDF-1.7"])
def test_pdf_marker_in_html_text_or_after_sniff_budget_does_not_select_pdf(body):
    assert document_suffix(ROOT + "download", "text/html", body) is None
    assert reject_unsupported_binary(body, "text/html") is None


def test_pdf_sniff_window_includes_only_complete_header_marker():
    assert document_suffix(ROOT + "download", "text/html", b" " * 1019 + b"%PDF-1.7") == ".pdf"
    assert document_suffix(ROOT + "download", "text/html", b" " * 1020 + b"%PDF-1.7") is None


class ExactFetcher:
    def __init__(self, url, content):
        self.response = FetchResult(url, content, "text/html", 200)
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        assert url == self.response.url, "Only the declared synthetic URL may be read"
        return self.response

    async def aclose(self):
        pass


@pytest.mark.parametrize("kind", ["epub", "hwpx", "pdf"])
@pytest.mark.parametrize("route", ["scrape", "query_docs"])
async def test_public_read_routes_use_supported_document_bytes_and_retain_original(tmp_path, kind, route):
    content = {"epub": lambda: large_epub(2001, late_compressed_marker=True),
               "hwpx": custom_root_hwpx,
               "pdf": lambda: b"\xef\xbb\xbf \n" + make_text_pdf(1, lambda _: "Original NOT 12.5")}[kind]()
    query = {"epub": "Original", "hwpx": "지원", "pdf": "Original"}[kind]
    url = ROOT + "download?kind=" + kind
    fetcher = ExactFetcher(url, content)
    crawler = CrawlerService(Settings(db_path=tmp_path / "isolated.db", browser=False), fetcher=fetcher)
    try:
        if route == "scrape":
            page = await crawler._scrape(url, "static", 0)
        else:
            result = await crawler.query_docs(query, root_url=ROOT, urls=[url])
            if kind == "pdf":
                assert result["status"] == "partial" and result["sections"] == []
                metadata, = result["pages"]
                assert metadata["status"] == "read"
                assert metadata["section_omission_reason"] == PDF_QUOTE_HOLD
                assert metadata["source_limits"]["quote_eligible"] is False
                assert metadata["read_document_hint"] == {"url_or_path": url}
                assert "Original NOT 12.5" in crawler.read_archive(url)["markdown"]
            else:
                assert result["sections"], result
            page = crawler.archive.get(url, 3600)
        assert page["engine"] == {"pdf": "pypdf", "epub": "epub", "hwpx": "hwpx"}[kind]
        assert crawler.originals.read(page["original"]) == content
        assert fetcher.calls == [url]
    finally:
        await crawler.aclose()
