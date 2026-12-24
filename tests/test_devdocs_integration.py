"""Real CrawlerService wiring against synthetic, network-free documentation."""

from datetime import datetime
import hashlib
import json
from pathlib import Path

import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import RESPONSE_BYTES
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.service import CrawlerService

ROOT = "https://integration.example.test/docs/"
URL = ROOT + "model-config.md"
MD = Path(__file__).with_name("fixtures").joinpath("devdocs/model-config.md").read_bytes()


class SyntheticFetcher:
    def __init__(self, responses=None, *, forbid=False):
        self.responses, self.calls = responses or {}, []
        self.forbid, self.closed = forbid, False

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.forbid:
            raise AssertionError("Cached documentation must not attempt any network request")
        value = self.responses.get(url)
        if value is None:
            raise CrawlerNetworkError("Synthetic endpoint absent", url=url, status_code=404)
        if isinstance(value, Exception):
            raise value
        return value

    async def aclose(self):
        self.closed = True


def response(url=URL, content=MD, content_type="text/markdown", headers=None):
    return FetchResult(url, content, content_type, 200, headers or {})


@pytest.fixture
def settings(tmp_path, monkeypatch):
    def forbidden_env(*args, **kwargs):
        raise AssertionError("Integration fixtures must not read a .env file")

    monkeypatch.setattr("local_crawler.config.load_dotenv", forbidden_env)
    return Settings(db_path=tmp_path / "isolated-docs.db", document_root=tmp_path / "inbox",
                    browser=False, keep_originals="off")


@pytest.fixture
async def service(settings):
    fetcher = SyntheticFetcher({URL: response(headers={"etag": 'W/"integration-source"',
        "last-modified": "Mon, 01 Dec 2025 00:00:00 GMT", "content-language": "en"})})
    instance = CrawlerService(settings, fetcher=fetcher)
    yield instance, fetcher
    await instance.aclose()


async def test_service_registry_list_requires_no_network_and_preserves_pending_status(service):
    instance, fetcher = service
    listed = await instance.map_docs()
    assert {"claude-code", "python"} <= {site["id"] for site in listed["sites"]}
    assert fetcher.calls == []
    assert instance.devdocs.fetcher is fetcher


async def test_service_map_and_query_use_same_source_and_exact_original_offsets(service):
    instance, fetcher = service
    fetcher.responses.update({
        ROOT + "llms.txt": response(ROOT + "llms.txt", f"- [Model configuration]({URL}): --model --effort --autocompact\n".encode(), "text/plain"),
        ROOT: response(ROOT, b'<html><body><a href="model-config.md">Model configuration</a></body></html>', "text/html"),
        "https://integration.example.test/sitemap.xml": response("https://integration.example.test/sitemap.xml", b"<urlset/>", "application/xml"),
    })
    mapped = await instance.map_docs(root_url=ROOT, filter="model", limit=10)
    assert [entry["url"] for entry in mapped["entries"]] == [URL]
    discovery_calls = len(fetcher.calls)
    result = await instance.query_docs("--autocompact 1M", root_url=ROOT)
    assert result["sections"] and result["scope"]["official_status"] == "user_supplied_unverified"
    assert result["discovery"]["requests"] == 0
    assert len(fetcher.calls) == discovery_calls + 1
    saved = instance.archive.get(URL, 3600)
    assert saved["markdown"] == MD.decode("utf-8")
    assert saved["devdocs"]["http_etag"] == 'W/"integration-source"'
    assert saved["devdocs"]["http_last_modified"] == "Mon, 01 Dec 2025 00:00:00 GMT"
    for section in result["sections"]:
        assert saved["markdown"][slice(*section["char_range"])] == section["text"]
        assert section["content_sha256"] == hashlib.sha256(saved["markdown"].encode()).hexdigest()
        assert section["retrieved_at"] == saved["devdocs"]["retrieved_at"]
    assert fetcher.calls[-1][1]["scope_prefix"] == ROOT
    assert fetcher.calls[-1][1].get("respect_robots", True) is True


async def test_fresh_service_reads_archived_devdocs_with_zero_network(settings):
    first_fetcher = SyntheticFetcher({URL: response(headers={"etag": '"original"'})})
    first = CrawlerService(settings, fetcher=first_fetcher)
    try:
        fresh = await first.query_docs("--model", root_url=ROOT, urls=[URL])
        captured = first.archive.get(URL, 3600)
    finally:
        await first.aclose()
    assert fresh["sections"] and first_fetcher.closed
    blocked = SyntheticFetcher(forbid=True)
    second = CrawlerService(settings, fetcher=blocked)
    try:
        cached = await second.query_docs("--model", root_url=ROOT, urls=[URL])
        after = second.archive.get(URL, 3600)
    finally:
        await second.aclose()
    assert blocked.calls == [] and blocked.closed
    assert cached["pages"][0]["status"] == "cached"
    assert cached["limits"]["page_requests"] == 0
    assert after["markdown"] == captured["markdown"]
    assert after["fetched_at"] == captured["fetched_at"]
    assert cached["sections"][0]["http_etag"] == '"original"'
    assert cached["sections"][0]["retrieved_at"] == fresh["sections"][0]["retrieved_at"]


async def test_zero_ttl_really_refreshes_bytes_and_source_hash(service):
    instance, fetcher = service
    original = await instance.query_docs("--model", root_url=ROOT, urls=[URL])
    replacement = MD.replace(b"claude-opus-5-5", b"synthetic-new-model")
    fetcher.responses[URL] = response(content=replacement, headers={"etag": '"new"'})
    fresh = await instance.query_docs("--model", root_url=ROOT, urls=[URL], ttl_hours=0)
    assert len(fetcher.calls) == 2
    assert fresh["pages"][0]["status"] == "read"
    assert fresh["sections"][0]["content_sha256"] != original["sections"][0]["content_sha256"]
    saved = instance.archive.get(URL, 3600)
    assert saved["markdown"] == replacement.decode()
    assert saved["devdocs"]["http_etag"] == '"new"'
    datetime.fromisoformat(saved["fetched_at"])


@pytest.mark.parametrize("mime", ["text/markdown", "text/x-markdown; charset=utf-8"])
async def test_scrape_markdown_mime_preserves_strict_utf8_bom_crlf_and_spaces(settings, mime):
    raw = b"\xef\xbb\xbf" + "# 한국어 설정\r\n\r\n--model  두 칸  \r\n".encode()
    fetcher = SyntheticFetcher({URL: response(content=raw, content_type=mime)})
    instance = CrawlerService(settings, fetcher=fetcher)
    try:
        result = await instance.scrape_url(URL, mode="static")
        saved = instance.archive.get(URL, 3600)
    finally:
        await instance.aclose()
    assert result["engine"] == "markdown-source"
    assert saved["markdown"] == raw[3:].decode("utf-8")
    assert len(fetcher.calls) == 1


async def test_service_html_alternate_uses_original_markdown_validators(settings):
    html_url = ROOT + "model-config"
    raw = b'<html><head><link rel="alternate" type="text/markdown" href="model-config.md"></head><body><main><h1>Model configuration</h1><p>Configure the model through --model.</p></main></body></html>'
    fetcher = SyntheticFetcher({html_url: response(html_url, raw, "text/html", {"etag": '"html"'}),
                               URL: response(headers={"etag": 'W/"markdown"'})})
    instance = CrawlerService(settings, fetcher=fetcher)
    try:
        result = await instance.query_docs("--model", root_url=ROOT, urls=[html_url])
        saved = instance.archive.get(html_url, 3600)
    finally:
        await instance.aclose()
    assert result["sections"][0]["representation"] == "markdown-source"
    assert result["sections"][0]["http_etag"] == 'W/"markdown"'
    assert result["pages"][0]["final_url"] == URL
    assert saved["markdown"] == MD.decode()
    assert saved["devdocs"]["raw_sha256"] == hashlib.sha256(MD).hexdigest()
    assert len(fetcher.calls) == 2


async def test_text_plain_is_not_promoted_to_markdown_without_signal(settings):
    plain_url = ROOT + "plain-resource"
    fetcher = SyntheticFetcher({plain_url: response(plain_url, b"# Heading\nordinary text\n", "text/plain")})
    instance = CrawlerService(settings, fetcher=fetcher)
    try:
        result = await instance.scrape_url(plain_url, mode="static")
        saved = instance.archive.get(plain_url, 3600)
    finally:
        await instance.aclose()
    assert result["engine"] == "plain-text"
    assert saved["engine"] == "plain-text" and saved.get("representation") != "markdown-source"


@pytest.mark.parametrize("content,mime", [(b"# Broken\xff", "text/markdown"),
                                         (b"<html><body># Heading</body></html>", "text/markdown"),
                                         (b"binary", "application/octet-stream")])
async def test_unsupported_or_invalid_markdown_is_not_saved_by_scrape(settings, content, mime):
    fetcher = SyntheticFetcher({URL: response(content=content, content_type=mime)})
    instance = CrawlerService(settings, fetcher=fetcher)
    try:
        with pytest.raises(ValueError):
            await instance.scrape_url(URL, mode="static")
        assert instance.archive.get(URL, 3600) is None
    finally:
        await instance.aclose()


@pytest.mark.parametrize("failure,expected", [
    (CrawlerNetworkError("robots.txt disallows this URL.", url=URL, code="robots_disallowed"), "robots_disallowed"),
    (CrawlerNetworkError("URL or redirect left the requested crawl scope.", url="https://elsewhere.example.test/x", code="redirect_out_of_scope"), "redirect_out_of_scope"),
    (ValueError("unsupported MIME"), "unsupported"),
])
async def test_service_query_keeps_denial_or_unsupported_distinct_from_read(settings, failure, expected):
    fetcher = SyntheticFetcher({URL: failure})
    instance = CrawlerService(settings, fetcher=fetcher)
    try:
        result = await instance.query_docs("--model", root_url=ROOT, urls=[URL])
        assert result["pages"][0]["status"] == expected
        assert not result["sections"]
        assert instance.archive.get(URL, 3600) is None
    finally:
        await instance.aclose()


async def test_service_query_response_budget_keeps_source_ranges_valid(settings):
    large = ("# 큰 문서\n" + "".join(f"\n## 설정 {i}\n\n" + "모델 설정 옵션 " * 1100 for i in range(12))).encode()
    fetcher = SyntheticFetcher({URL: response(content=large)})
    instance = CrawlerService(settings, fetcher=fetcher)
    try:
        result = await instance.query_docs("모델 설정 옵션", root_url=ROOT, urls=[URL],
                                           max_sections=10, max_chars_per_section=12000)
        saved = instance.archive.get(URL, 3600)
    finally:
        await instance.aclose()
    assert result["sections"]
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= RESPONSE_BYTES
    assert all(saved["markdown"][slice(*s["char_range"])] == s["text"] for s in result["sections"])
