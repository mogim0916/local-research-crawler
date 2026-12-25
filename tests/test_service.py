"""Service integration tests with real extraction/storage and a bounded fake web."""

import asyncio
import threading
from html import escape
from io import BytesIO

import pytest
from pypdf import PdfReader, PdfWriter
from test_documents import make_pdf

from local_crawler import pdf_reading
from local_crawler.config import MIB, Settings
from local_crawler.network import CrawlerNetworkError, FetchResult, normalize_url, url_in_scope
from local_crawler.service import CrawlerService


class FakeFetcher:
    def __init__(self):
        self.responses: dict[str, FetchResult | Exception] = {}
        self.calls: list[tuple[str, str | None]] = []
        self.downloaded: list[str] = []
        self.closed = False

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None, max_bytes=None):
        clean = normalize_url(url)
        self.calls.append((clean, scope_prefix))
        if clean not in self.responses:
            raise CrawlerNetworkError("Fixture resource not found", url=clean, status_code=404)
        response = self.responses[clean]
        if isinstance(response, Exception):
            raise response
        # A real SafeFetcher validates every redirect before downloading its body.
        # The fake models that contract so service scope propagation is testable.
        if scope_prefix and not url_in_scope(response.url, scope_prefix):
            raise CrawlerNetworkError("Redirect left the requested crawl scope.", url=response.url)
        self.downloaded.append(response.url)
        return response

    async def aclose(self):
        self.closed = True

    def add(self, url, content, content_type="text/html; charset=utf-8", *, final_url=None):
        self.responses[normalize_url(url)] = FetchResult(
            url=normalize_url(final_url or url), content=content,
            content_type=content_type, status_code=200,
        )


@pytest.fixture
def service(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    fetcher = FakeFetcher()
    instance = CrawlerService(
        Settings(db_path=tmp_path / "archive.db", document_root=inbox), fetcher=fetcher,
    )
    return instance, fetcher


def article_html(*, links=(), encoding="utf-8", marker="연구 자료"):
    paragraphs = [
        ("이 문서는 공부 자료를 수집하고 출처를 보관하는 방법을 설명합니다. "
         "기사를 읽을 때에는 제목과 작성자를 살피고 원문 링크를 함께 기록합니다."),
        ("수집한 본문은 컴퓨터 안의 보관함에 저장합니다. 인터넷 연결이 없어도 "
         "이미 저장한 연구 내용을 검색하고 필요한 부분을 다시 읽을 수 있습니다."),
        ("자료를 비교할 때에는 발표한 날짜와 근거가 무엇인지 확인합니다. "
         "설명이 다른 부분은 그대로 구별하고 아직 알 수 없는 사실을 추측하지 않습니다."),
        ("긴 문서를 나누어 읽으면 앞뒤 맥락을 유지하면서 필요한 내용을 찾기 쉽습니다. "
         "각 부분에는 원래 출처를 남겨 나중에도 다시 확인할 수 있도록 합니다."),
    ]
    charset = "euc-kr" if encoding == "cp949" else encoding
    html = (
        f'<html lang="ko"><head><meta charset="{charset}">'
        f"<title>{escape(marker)} | 공부 기록</title>"
        '<meta name="author" content="재희">'
        '<meta property="article:published_time" content="2026-11-30T09:00:00+09:00">'
        "</head><body><nav>메뉴</nav><main><article>"
        f"<h1>{escape(marker)}</h1>"
        + "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
        + "".join(f'<p><a href="{escape(url, quote=True)}">관련 문서 {i}</a></p>'
                  for i, url in enumerate(links))
        + "</article></main><footer>사이트 메뉴</footer></body></html>"
    )
    return html.encode(encoding)


@pytest.mark.parametrize("encoding", ["utf-8", "cp949"])
async def test_real_korean_html_extraction_and_legacy_encoding(service, encoding):
    crawler, fetcher = service
    url = "https://example.com/article"
    fetcher.add(url, article_html(encoding=encoding),
                "text/html; charset=euc-kr" if encoding == "cp949" else "text/html; charset=utf-8")
    result = await crawler.scrape_url(url)
    assert "자료" in result["title"]
    assert "공부 자료를 수집하고" in result["markdown"]
    assert "재희" in result["authors"]
    assert "�" not in result["markdown"]
    assert result["engine"] == "markdownify:generic"
    assert result["cached"] is False
    assert result["final_url"] == url
    assert result["content_chars"] == len(result["markdown"])
    assert "links" not in result


async def test_cached_second_read_and_offline_search_and_paginated_read(service):
    crawler, fetcher = service
    url = "https://example.com/article"
    fetcher.add(url, article_html())
    first = await crawler.scrape_url(url + "?utm_source=mail#section")
    fetcher.responses.clear()  # Everything after this point must work offline.
    second = await crawler.scrape_url(url)
    assert second["markdown"] == first["markdown"]
    assert second["cached"] is True
    assert len(fetcher.calls) == 1
    assert crawler.search_archive("공부 자료")[0]["url"] == url
    chunks = []
    offset = 0
    while True:
        part = crawler.read_archive(url, offset=offset, max_chars=100)
        assert part["cached"] is True
        assert part["offset"] == offset
        assert len(part["markdown"]) <= 100
        chunks.append(part["markdown"])
        if part["next_offset"] is None:
            break
        offset = part["next_offset"]
    assert "".join(chunks) == first["markdown"]
    assert len(fetcher.calls) == 1


async def test_pdf_is_downloaded_once_and_public_parse_reuses_archive(service):
    crawler, fetcher = service
    url = "https://example.com/paper"
    fetcher.add(url, make_pdf("Shared research findings"), "application/pdf")
    first = await crawler.scrape_url(url)
    second = await crawler.parse_document(url)
    assert first["engine"] == "pypdf"
    assert "Shared research findings" in first["markdown"]
    assert second["cached"] is True
    assert len(fetcher.calls) == 1
    assert crawler.search_archive("findings")[0]["url"] == url


async def test_plain_text_preserves_literal_markup(service):
    crawler, fetcher = service
    url = "https://example.com/source.txt"
    text = "Plain text code example: print(<value>) and <b>literal</b> tags.\n" * 12
    fetcher.add(url, text.encode("utf-8"), "text/plain; charset=utf-8")
    result = await crawler.scrape_url(url)
    assert result["markdown"].strip() == text.strip()
    assert "<value>" in result["markdown"]
    assert "<b>literal</b>" in result["markdown"]


async def test_large_document_response_is_bounded_but_archive_keeps_remainder(service):
    crawler, fetcher = service
    url = "https://example.com/long.pdf"
    fetcher.add(url, make_pdf("A" * 65_010), "application/pdf")
    result = await crawler.scrape_url(url)
    assert len(result["markdown"]) == 60_000
    assert result["truncated"] is True
    assert result["content_chars"] > 65_000
    remainder = crawler.read_archive(url, offset=60_000, max_chars=40_000)
    assert result["markdown"] + remainder["markdown"] == crawler.archive.get(url, 3600)["markdown"]
    assert remainder["next_offset"] is None
    assert remainder["truncated"] is False


@pytest.mark.parametrize("history", ["document_captures", "document_revisions", "page_revisions"])
async def test_document_history_is_referenced_without_expanding_default_response(service, history):
    crawler, fetcher = service
    url = "https://example.com/history.pdf"
    fetcher.add(url, make_pdf("Current document text"), "application/pdf")
    await crawler.scrape_url(url)
    page = crawler.archive.get(url, 3600)
    evidence = [{"previous_markdown": "synthetic preserved evidence " * 40_000}]
    page[history] = evidence
    crawler.archive.save(page)
    response = await crawler.scrape_url(url)
    assert history not in response
    assert response[history + "_count"] == 1 and response[history + "_field"] == "/" + history
    assert len(str(response)) < 20_000
    assert crawler.archive.get(url, 3600)[history] == evidence
    field = crawler.read_archive(url, field="/" + history, max_chars=1000)
    assert "synthetic preserved evidence" in field["value_json"] and field["next_offset"]


async def test_local_inbox_document_is_archived_and_outside_paths_are_rejected(service, tmp_path):
    crawler, fetcher = service
    data = make_pdf("Local inbox research")
    local_path = crawler.settings.document_root / "paper.pdf"
    local_path.write_bytes(data)
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(data)
    result = await crawler.parse_document("paper.pdf")
    assert result["url"] == local_path.as_uri()
    assert "Local inbox research" in crawler.read_archive(result["url"])["markdown"]
    for path in ("../outside.pdf", str(outside)):
        with pytest.raises(ValueError, match="CRAWLER_DOCUMENT_ROOT"):
            await crawler.parse_document(path)
    assert fetcher.calls == []


async def test_http_service_refuses_even_a_valid_inbox_file(service):
    crawler, fetcher = service
    local_path = crawler.settings.document_root / "paper.pdf"
    local_path.write_bytes(make_pdf("Private inbox text"))
    remote = CrawlerService(crawler.settings, allow_local_files=False, fetcher=fetcher)
    with pytest.raises(ValueError, match="HTTP"):
        await remote.parse_document(str(local_path))
    assert remote.search_archive("Private") == []
    assert fetcher.calls == []


async def test_dynamic_mode_explicitly_fails_without_fetch_or_empty_cache(service):
    crawler, fetcher = service
    with pytest.raises(ValueError, match="동적 브라우저"):
        await crawler.scrape_url("https://example.com/article", mode="dynamic")
    assert fetcher.calls == []
    assert crawler.archive.get("https://example.com/article", 3600) is None


async def test_empty_extraction_does_not_poison_archive(service):
    crawler, fetcher = service
    url = "https://example.com/empty"
    fetcher.add(url, b"<html><head><title>Loading</title></head><body></body></html>")
    with pytest.raises(ValueError, match="본문"):
        await crawler.scrape_url(url)
    assert crawler.archive.get(url, 3600) is None


async def test_crawl_max_depth_zero_fetches_only_start_page(service):
    crawler, fetcher = service
    root = "https://example.com/docs/"
    fetcher.add(root, article_html(links=["/docs/a"]))
    result = await crawler.crawl_docs(root, max_depth=0)
    assert result["saved"] == result["attempted"] == 1
    assert [call[0] for call in fetcher.calls] == [root]
    assert "markdown" not in result["results"][0]
    assert len(result["results"][0]["excerpt"]) <= 500


async def test_crawl_max_pages_and_scope_filter_links_before_fetch(service):
    crawler, fetcher = service
    root = "https://example.com/docs/"
    fetcher.add("https://example.com/sitemap.xml", b"<urlset/>", "application/xml")
    fetcher.add(root, article_html(links=["/docs/a", "/docs/a#duplicate", "/docs/b",
                                        "/docs-extra/leak", "https://other.example/docs/a"]))
    fetcher.add("https://example.com/docs/a", article_html(links=["/docs/a/deeper"]))
    result = await crawler.crawl_docs(root, max_pages=2, max_depth=2)
    assert result["saved"] == result["attempted"] == 2
    assert [call[0] for call in fetcher.calls] == [
        "https://example.com/sitemap.xml", root, "https://example.com/docs/a",
    ]


async def test_sitemap_cannot_seed_outside_scope_or_bypass_max_depth(service):
    crawler, fetcher = service
    root = "https://example.com/docs/"
    sitemap = b'''<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://example.com/docs/one</loc></url>
      <url><loc>https://example.com/docs/deeper/two</loc></url>
      <url><loc>https://example.com/docs-other</loc></url>
      <url><loc>https://outside.example/docs/leak</loc></url>
    </urlset>'''
    fetcher.add("https://example.com/sitemap.xml", sitemap, "application/xml")
    fetcher.add(root, article_html())
    fetcher.add("https://example.com/docs/one", article_html())
    result = await crawler.crawl_docs(root, max_pages=10, max_depth=1)
    assert result["saved"] == result["attempted"] == 2
    assert [call[0] for call in fetcher.calls] == [
        "https://example.com/sitemap.xml", root, "https://example.com/docs/one",
    ]


async def test_shorter_page_link_updates_depth_of_url_already_seeded_by_sitemap(service):
    crawler, fetcher = service
    root = "https://example.com/docs/"
    shortcut = "https://example.com/docs/a/b"
    child = "https://example.com/docs/a/b/c"
    sitemap = f"<urlset><url><loc>{shortcut}</loc></url></urlset>".encode()
    fetcher.add("https://example.com/sitemap.xml", sitemap, "application/xml")
    fetcher.add(root, article_html(links=[shortcut]))
    fetcher.add(shortcut, article_html(links=[child]))
    fetcher.add(child, article_html())
    result = await crawler.crawl_docs(root, max_pages=5, max_depth=2)
    # This is two actual link hops: root -> shortcut -> child. Its longer
    # sitemap-derived path must not hide the shorter reachable depth.
    assert result["saved"] == 3
    assert [item["url"] for item in result["results"]] == [root, shortcut, child]


async def test_crawl_redirect_outside_prefix_is_not_downloaded_or_archived(service):
    crawler, fetcher = service
    root = "https://example.com/docs/"
    escaped = "https://example.com/private-collection/article"
    fetcher.add(root, article_html(marker="Escapedsecret"), final_url=escaped)
    result = await crawler.crawl_docs(root, max_depth=0)
    assert result["saved"] == 0
    assert "scope" in result["results"][0]["error"].lower()
    assert fetcher.downloaded == []
    assert crawler.archive.get(root, 3600) is None
    assert crawler.search_archive("Escapedsecret") == []


@pytest.mark.parametrize("kwargs", [{"max_pages": 0}, {"max_pages": 51}, {"max_depth": -1},
                                    {"max_depth": 6}, {"url_prefix": "https://other.example/docs"}])
async def test_invalid_crawl_bounds_rejected_before_network(service, kwargs):
    crawler, fetcher = service
    with pytest.raises(ValueError):
        await crawler.crawl_docs("https://example.com/docs/", **kwargs)
    assert fetcher.calls == []


async def test_service_closes_injected_fetcher(service):
    crawler, fetcher = service
    await crawler.aclose()
    assert fetcher.closed is True


def padded_pdf(size: int) -> bytes:
    # Trailing bytes after %%EOF keep the PDF valid but make it larger than a limit.
    content = make_pdf("Sized research text")
    return content + b"\n%" + b"0" * (size - len(content) - 2)


@pytest.mark.parametrize("raw,expected", [
    (None, 10 * MIB), ("", 10 * MIB), ("  ", 10 * MIB), ("1", MIB), ("64", 64 * MIB), (" 40 ", 40 * MIB),
])
def test_download_limit_from_env(monkeypatch, tmp_path, raw, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CRAWLER_MAX_DOWNLOAD_MB", raising=False)
    if raw is not None:
        monkeypatch.setenv("CRAWLER_MAX_DOWNLOAD_MB", raw)
    assert Settings.from_env().max_download_bytes == expected


@pytest.mark.parametrize("raw", ["0", "65", "-1", "1.5", "ten", "1e1", "+5", "\u0663"])
def test_invalid_download_limit_is_rejected_clearly(monkeypatch, tmp_path, raw):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_MAX_DOWNLOAD_MB", raw)
    with pytest.raises(ValueError, match="CRAWLER_MAX_DOWNLOAD_MB must be an integer from 1 to 64"):
        Settings.from_env()


@pytest.mark.parametrize("size", [0, MIB - 1, 65 * MIB, 1.5 * MIB, True])
def test_settings_reject_download_size_outside_supported_range(size):
    with pytest.raises(ValueError, match="1 to 64 MiB"):
        Settings(max_download_bytes=size)


async def test_configured_limit_reaches_url_parsing_and_message(tmp_path):
    fetcher = FakeFetcher()
    url = "https://example.com/big.pdf"
    fetcher.add(url, padded_pdf(MIB + 1), "application/pdf")
    small = CrawlerService(Settings(db_path=tmp_path / "small.db", max_download_bytes=MIB,
                                    max_document_bytes=MIB), fetcher=fetcher)
    with pytest.raises(ValueError, match=r"Document exceeds the 1 MiB input limit\."):
        await small._scrape(url, "static", 24)
    # The default 10 MiB would have accepted the same bytes, so the setting is what gates this read.
    default = CrawlerService(Settings(db_path=tmp_path / "default.db"), fetcher=fetcher)
    assert "Sized research text" in (await default._scrape(url, "static", 24))["markdown"]


async def test_input_beyond_old_ten_mib_limit_is_parsed_when_configured(tmp_path):
    fetcher = FakeFetcher()
    url = "https://example.com/large.pdf"
    fetcher.add(url, padded_pdf(10 * MIB + 1024), "application/pdf")
    crawler = CrawlerService(Settings(db_path=tmp_path / "a.db", max_download_bytes=12 * MIB), fetcher=fetcher)
    assert "Sized research text" in (await crawler._scrape(url, "static", 24))["markdown"]


async def test_inbox_uses_configured_limit_in_message_and_parser(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "big.pdf").write_bytes(padded_pdf(MIB + 1))
    small = CrawlerService(Settings(db_path=tmp_path / "s.db", document_root=inbox, max_download_bytes=MIB,
                                    max_document_bytes=MIB),
                           fetcher=FakeFetcher())
    with pytest.raises(ValueError, match=r"exceeds the 1 MiB input limit"):
        await small.parse_document("big.pdf")
    larger = CrawlerService(Settings(db_path=tmp_path / "l.db", document_root=inbox, max_download_bytes=12 * MIB),
                            fetcher=FakeFetcher())
    assert "Sized research text" in (await larger.parse_document("big.pdf"))["markdown"]
    (inbox / "huge.pdf").write_bytes(padded_pdf(10 * MIB + 1024))
    assert "Sized research text" in (await larger.parse_document("huge.pdf"))["markdown"]


def titleless_pdf(text: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_pdf(text))))
    writer.add_metadata({"/Title": ""})
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


async def test_fallback_title_applies_only_to_titleless_documents(service):
    crawler, fetcher = service
    bare, titled, page = ("https://example.com/files/1706.03762v7", "https://example.com/files/titled.pdf",
                          "https://example.com/files/page")
    fetcher.add(bare, titleless_pdf("Body without a title"), "application/pdf")
    fetcher.add(titled, make_pdf("Body with a title"), "application/pdf")
    fetcher.add(page, article_html(marker="Own HTML title"))
    kwargs = {"fallback_title": "Resolved Title", "fallback_title_provenance": "Resolved scholarly metadata (arxiv)"}
    read = await crawler._scrape(bare, "static", 24, **kwargs)
    assert (read["title"], read["title_provenance"]) == ("Resolved Title", "Resolved scholarly metadata (arxiv)")
    assert crawler.archive.get(bare, 3600)["title"] == "Resolved Title"
    assert (await crawler._scrape(titled, "static", 24, **kwargs))["title"] == "Research sample"
    assert "Resolved" not in (await crawler._scrape(page, "static", 24, **kwargs))["title"]


async def test_titleless_document_without_fallback_keeps_file_name(service):
    crawler, fetcher = service
    url = "https://example.com/files/1706.03762v7"
    fetcher.add(url, titleless_pdf("Body without a title"), "application/pdf")
    assert (await crawler._scrape(url, "static", 24))["title"] == "1706.03762v7"


async def test_slow_pdf_parse_does_not_block_html_extraction(service, monkeypatch):
    crawler, fetcher = service
    pdf_url, html_url = "https://example.com/slow.pdf", "https://example.com/quick"
    fetcher.add(pdf_url, make_pdf("Slow document text"), "application/pdf")
    fetcher.add(html_url, article_html())
    started, release = threading.Event(), threading.Event()
    real_parse = pdf_reading.parse_document_bytes

    def slow_parse(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(pdf_reading, "parse_document_bytes", slow_parse)
    slow = asyncio.create_task(crawler._scrape(pdf_url, "static", 24))
    try:
        while not started.is_set():
            await asyncio.sleep(0.01)
        quick = await asyncio.wait_for(crawler._scrape(html_url, "static", 24), 5)
        assert "연구 자료" in quick["title"]
        assert not slow.done()
    finally:
        release.set()
    assert "Slow document text" in (await slow)["markdown"]
