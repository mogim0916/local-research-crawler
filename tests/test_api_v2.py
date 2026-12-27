"""Tests for the Firecrawl v2 compatible FastAPI router."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pypdf import PdfWriter

from local_crawler.api_v2 import (
    DOCUMENTED_UNIMPLEMENTED_ROUTES,
    MAX_PAGE_RESPONSE_BYTES,
    OPTION_TABLES,
    body_limit,
    build_v2_router,
)
from local_crawler.config import MIB, Settings
from local_crawler.crawl_contract import (
    CrawlRequest,
    JobCounts,
    JobRecord,
    PageRead,
    ReadOptions,
    ReadProblem,
    ResultPage,
    TaskError,
    Validators,
)
from local_crawler.webhooks import WebhookDispatcher

# Option names and operations of the public v2 description, and what the official Python SDK really sends.
SURFACE = json.loads((Path(__file__).parent / "fixtures/firecrawl_v2_surface.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Fakes implementing the crawl_contract protocols
# ---------------------------------------------------------------------------

class FakeArchive:
    def __init__(self):
        self.rows: dict[str, tuple[dict[str, Any], float]] = {}

    def seed(self, url: str, page: dict[str, Any], *, age_seconds: float = 10.0) -> None:
        ts = time.time() - age_seconds
        stored = dict(page)
        stored.setdefault("fetched_at", ts)
        self.rows[url] = (stored, ts)

    def get(self, url: str, ttl_seconds: float) -> dict[str, Any] | None:
        item = self.rows.get(url)
        if item is None:
            return None
        page, ts = item
        if time.time() - ts >= ttl_seconds:
            return None
        return dict(page)


class FakeFetcher:
    def __init__(self, ips: dict[str, list[str]] | None = None):
        self.ips = ips or {"hooks.example.com": ["93.184.216.34"]}

    async def _resolver(self, host: str, _port: int) -> list[str]:
        if host not in self.ips:
            raise OSError(f"unmapped host {host}")
        return list(self.ips[host])


class FakeService:
    def __init__(self):
        self.archive = FakeArchive()
        self.fetcher = FakeFetcher()
        self.search_calls: list[dict[str, Any]] = []
        self.search_response: dict[str, Any] = {
            "status": "ok",
            "results": [
                {"url": "https://a.example/1", "title": "한국어 결과 1", "snippet": "첫 번째 설명"},
                {"url": "https://b.example/2", "title": "Result 2", "snippet": "Second snippet"},
            ],
            "warnings": [],
        }

    async def search_web(self, *, query: str, limit: int = 10, domains: list[str] | None = None,
                         category: str = "all", language: str | None = None) -> dict[str, Any]:
        self.search_calls.append({"query": query, "limit": limit, "domains": domains})
        return self.search_response


class FakeReader:
    def __init__(self):
        self.calls: list[tuple[str, ReadOptions]] = []
        self.pages: dict[str, PageRead | Exception] = {}

    async def read(self, url: str, options: ReadOptions, *, scope=None, validators=None) -> PageRead:
        self.calls.append((url, options))
        value = self.pages.get(url)
        if isinstance(value, Exception):
            raise value
        if isinstance(value, PageRead):
            return value
        return PageRead(
            url=url,
            final_url=url,
            status_code=200,
            title="예시 페이지",
            markdown="# 안녕하세요\n\n[링크](https://example.com/a) ![img](data:image/png;base64,AAAA)",
            links=("https://example.com/a",),
            images=("https://example.com/i.png",),
            metadata={"language": "ko", "description": "설명"},
            canonical_url=url,
            html="<html><body><main><h1>안녕하세요</h1></main></body></html>",
            raw_html=(
                "<html><body><nav>네비게이션</nav>"
                "<main class='content'><h1 data-id='t1' class='a b'>안녕하세요</h1>"
                "<p class='drop'>광고</p>"
                "<table><tr><td>셀</td></tr></table>"
                "<a href='/rel'>  상대 링크  </a></main>"
                "<footer>바닥글</footer></body></html>"
            ),
            validators=Validators(etag='"v1"'),
            content_sha256="0" * 64,
        )

    async def crawl_delay(self, url: str) -> float | None:
        return None


@dataclass
class _StoredJob:
    record: JobRecord
    request_obj: CrawlRequest
    docs: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    errs: list[TaskError] = field(default_factory=list)
    use_gapped_seq: bool = False


class FakeManager:
    def __init__(self):
        self.jobs: dict[str, _StoredJob] = {}
        self.map_links: list[dict[str, Any]] = [{"url": "https://example.com/docs", "title": "Docs"}]
        self.map_warnings: list[str] = []
        self.map_delay: float = 0.0
        self.last_map_request: tuple[CrawlRequest, str | None] | None = None

    async def start(self, request: CrawlRequest) -> JobRecord:
        job_id = str(uuid.uuid4())
        now = time.time()
        record = JobRecord(
            id=job_id,
            kind=request.kind,
            status="scraping",
            request=request.to_json(),
            created_at=now,
            updated_at=now,
            expires_at=now + request.ttl_seconds,
            counts=JobCounts(total=len(request.urls), queued=len(request.urls)),
        )
        self.jobs[job_id] = _StoredJob(record=record, request_obj=request)
        return record

    def set_status(self, job_id: str, status: str, *, error: str | None = None) -> None:
        item = self.jobs[job_id]
        r = item.record
        item.record = JobRecord(
            id=r.id, kind=r.kind, status=status, request=r.request,
            created_at=r.created_at, updated_at=time.time(), expires_at=r.expires_at,
            counts=JobCounts(total=max(r.counts.total, len(item.docs)), completed=len(item.docs)),
            error=error,
        )

    def append_doc(self, job_id: str, doc: dict[str, Any], *, seq: int | None = None) -> None:
        item = self.jobs[job_id]
        assigned = seq if seq is not None else (len(item.docs) + 1 if item.use_gapped_seq else len(item.docs))
        item.docs.append((assigned, doc))
        r = item.record
        item.record = JobRecord(
            id=r.id, kind=r.kind, status=r.status, request=r.request,
            created_at=r.created_at, updated_at=time.time(), expires_at=r.expires_at,
            counts=JobCounts(total=max(r.counts.total, len(item.docs)), completed=len(item.docs)),
        )

    async def status(self, job_id: str) -> JobRecord | None:
        item = self.jobs.get(job_id)
        return item.record if item else None

    async def results(self, job_id: str, *, after: int = 0, limit: int = 100) -> ResultPage:
        item = self.jobs[job_id]
        if item.use_gapped_seq:
            filtered = [(s, d) for s, d in item.docs if s > after]
            batch = filtered[:limit]
            has_more = len(filtered) > limit
            next_after = batch[-1][0] if has_more and batch else None
            return ResultPage(tuple(d for _, d in batch), next_after)
        slice_docs = item.docs[after:after + limit]
        has_more = after + limit < len(item.docs)
        next_after = after + limit if has_more else None
        return ResultPage(tuple(d for _, d in slice_docs), next_after)

    async def errors(self, job_id: str) -> list[TaskError]:
        return list(self.jobs[job_id].errs)

    async def active(self) -> list[JobRecord]:
        return [j.record for j in self.jobs.values() if j.record.status in ("scraping", "paused")]

    async def cancel(self, job_id: str) -> JobRecord | None:
        if job_id not in self.jobs:
            return None
        self.set_status(job_id, "cancelled")
        return self.jobs[job_id].record

    async def wait(self, job_id: str, timeout_seconds: float) -> JobRecord | None:
        return await self.status(job_id)

    async def resume_interrupted(self) -> int:
        return 0

    async def discover(self, request: CrawlRequest, *, search: str | None = None):
        self.last_map_request = (request, search)
        if self.map_delay:
            await asyncio.sleep(self.map_delay)
        return list(self.map_links), list(self.map_warnings)

    async def aclose(self) -> None:
        return None


def _build_app(
    *,
    service: FakeService | None = None,
    manager: FakeManager | None = None,
    reader: FakeReader | None = None,
    settings: Settings | None = None,
    webhook_dispatcher: WebhookDispatcher | None = None,
):
    svc = service or FakeService()
    mgr = manager or FakeManager()
    rdr = reader or FakeReader()
    st = settings or Settings(max_download_bytes=1 * MIB)
    app = FastAPI()
    router = build_v2_router(
        service=svc,
        manager=mgr,
        reader=rdr,
        settings=st,
        webhook_dispatcher=webhook_dispatcher,
    )
    app.include_router(router)
    return app, svc, mgr, rdr, router


def _make_pdf_bytes(pages: list[str]) -> bytes:
    """Create a tiny valid multi-page PDF with real text streams via pypdf."""
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in pages:
        page = writer.add_blank_page(width=300, height=300)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
        })
        stream = DecodedStreamObject()
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream.set_data(f"BT /F1 12 Tf 20 200 Td ({escaped}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _request(app: FastAPI, method: str, path: str, **kwargs) -> httpx.Response:
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8765",
        ) as client:
            return await client.request(method, path, **kwargs)
    return asyncio.run(run())


# ---------------------------------------------------------------------------
# body_limit
# ---------------------------------------------------------------------------

def test_body_limit_rules():
    st = Settings(max_download_bytes=2 * MIB, max_document_bytes=2 * MIB)
    assert body_limit("/v2/parse", settings=st) == 3 * MIB
    assert body_limit("/v2/parse/", settings=st) == 3 * MIB
    assert body_limit("/v2/parse") == 51 * MIB
    assert body_limit("/v2/batch/scrape", settings=st) == 4 * MIB
    assert body_limit("/v2/batch/scrape/", settings=st) == 4 * MIB
    for path in (
        "/v2/scrape",
        "/v2/crawl",
        "/v2/map",
        "/v2/search",
        "/v2/parse/formats",
        "/v2/batch/scrape/1234",
        "/v2/parse/../scrape",
        "/v2/%70arse",
        "/v2/parse\r\n",
    ):
        assert body_limit(path, settings=st) == 65_536


# ---------------------------------------------------------------------------
# POST /v2/scrape
# ---------------------------------------------------------------------------

def test_scrape_formats_filters_attributes_and_screenshot():
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/full"] = PageRead(
        url="https://example.com/full",
        final_url="https://example.com/full",
        status_code=200,
        title="제목",
        markdown="# 안녕\n\n[문서](https://example.com/d) ![alt](data:image/png;base64,QUJD) ![ok](https://example.com/a.png)",
        links=("https://example.com/d",),
        images=("https://example.com/a.png",),
        raw_html=(
            "<html><body><nav>NAV</nav><main><h1 class='hero title' data-k='v1'>안녕</h1>"
            "<div class='ads'>AD</div><table><tr><td>표셀</td></tr></table>"
            "<a href='/x'>  이동  </a></main><footer>FOOT</footer></body></html>"
        ),
        screenshot_png=b"\x89PNG\r\n\x1a\nfake",
    )

    resp = _request(app, "POST", "/v2/scrape", json={
        "url": "https://example.com/full",
        "formats": [
            {"type": "markdown", "includeLinks": False},
            "html",
            "rawHtml",
            {"type": "links", "includeText": True},
            "images",
            {"type": "screenshot", "fullPage": True},
            {"type": "attributes", "selectors": [{"selector": "h1", "attribute": "class"}]},
        ],
        "onlyMainContent": False,
        "includeTags": ["main", "tr"],
        "excludeTags": [".ads"],
        "removeBase64Images": True,
        "waitFor": 250,
        "mobile": True,
        "timeout": 15000,
        "maxAge": 500,
        "origin": "sdk-py",
        "integration": "test",
        "auditMetadata": {"username": "researcher"},
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    data = body["data"]
    assert "NAV" not in data["markdown"]
    assert "FOOT" not in data["markdown"]
    assert "AD" not in data["markdown"]
    assert "표셀" in data["markdown"]
    assert "이동" in data["markdown"]
    assert "(/x)" not in data["markdown"]  # includeLinks=False
    assert data["links"] == ["https://example.com/d"]
    assert data["linksWithText"] == [{"url": "https://example.com/x", "text": "이동"}]
    assert data["images"] == ["https://example.com/a.png"]
    assert data["screenshot"] == "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    assert data["attributes"] == [{"selector": "h1", "attribute": "class", "values": ["hero title"]}]
    assert data["metadata"]["sourceURL"] == "https://example.com/full"
    assert data["metadata"]["statusCode"] == 200
    assert "NAV" in data["rawHtml"]
    # maxAge=500ms rounds up to 1s rather than 0s bypass.
    _, opts = rdr.calls[-1]
    assert opts.max_age_seconds == 1
    assert opts.wait_ms == 250
    assert opts.mobile is True
    assert opts.screenshot == "full"


def test_scrape_remove_base64_images_toggle():
    app, _, _, _, _ = _build_app()
    r_removed = _request(app, "POST", "/v2/scrape", json={"url": "https://example.com/b64"})
    assert r_removed.status_code == 200
    assert "base64 image removed" in r_removed.json()["data"]["markdown"]
    assert "data:image/png;base64,AAAA" not in r_removed.json()["data"]["markdown"]

    r_kept = _request(app, "POST", "/v2/scrape", json={
        "url": "https://example.com/b64",
        "removeBase64Images": False,
    })
    assert r_kept.status_code == 200
    assert "data:image/png;base64,AAAA" in r_kept.json()["data"]["markdown"]


def test_scrape_min_age_cache_only():
    app, svc, _, rdr, _ = _build_app()
    url = "https://example.com/cached"

    miss = _request(app, "POST", "/v2/scrape", json={"url": url, "minAge": 1})
    assert miss.status_code == 404
    assert miss.json()["code"] == "SCRAPE_NO_CACHED_DATA"
    assert rdr.calls == []

    svc.archive.seed(url, {"title": "Cached", "markdown": "캐시 본문", "status_code": 200}, age_seconds=5.0)
    hit = _request(app, "POST", "/v2/scrape", json={"url": url, "minAge": 1})
    assert hit.status_code == 200
    assert hit.json()["data"]["markdown"] == "캐시 본문"
    assert rdr.calls == []

    too_fresh = _request(app, "POST", "/v2/scrape", json={"url": url, "minAge": 60_000})
    assert too_fresh.status_code == 404
    assert too_fresh.json()["code"] == "SCRAPE_NO_CACHED_DATA"

    svc.archive.seed(url, {"title": "Old", "markdown": "오래된 캐시", "status_code": 200}, age_seconds=120.0)
    old_hit = _request(app, "POST", "/v2/scrape", json={"url": url, "minAge": 60_000})
    assert old_hit.status_code == 200
    assert old_hit.json()["data"]["markdown"] == "오래된 캐시"


@pytest.mark.parametrize("code,status_code,retry_after,expected_http", [
    ("timeout", None, None, 408),
    ("too_large", None, None, 413),
    ("robots_denied", None, None, 403),
    ("not_public", None, None, 403),
    ("login", None, None, 401),
    ("challenge", None, None, 403),
    ("unsupported", None, None, 400),
    ("http_error", 404, None, 404),
    ("http_error", 429, 7.2, 429),
    ("network", None, None, 500),
])
def test_scrape_maps_read_problems(code, status_code, retry_after, expected_http):
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/err"] = ReadProblem(
        f"fail:{code}", code=code, status_code=status_code, retry_after=retry_after
    )
    resp = _request(app, "POST", "/v2/scrape", json={"url": "https://example.com/err"})
    assert resp.status_code == expected_http
    body = resp.json()
    assert body["success"] is False
    assert "error" in body
    if expected_http == 429:
        assert resp.headers["retry-after"] == "8"


# ---------------------------------------------------------------------------
# Option validation coverage (refused options, defaults, unknown fields)
# ---------------------------------------------------------------------------

_SHARED_APP, _, _, _, _ = _build_app()


@pytest.mark.parametrize("endpoint,payload,expected_name", [
    ("/v2/scrape", {"url": "https://example.com", "actions": [{"type": "click"}]}, "actions"),
    ("/v2/scrape", {"url": "https://example.com", "headers": {"Cookie": "a=b"}}, "headers"),
    ("/v2/scrape", {"url": "https://example.com", "proxy": "enhanced"}, "proxy"),
    ("/v2/scrape", {"url": "https://example.com", "location": {"country": "KR"}}, "location"),
    ("/v2/scrape", {"url": "https://example.com", "formats": ["json"]}, "json"),
    ("/v2/scrape", {"url": "https://example.com", "formats": ["summary"]}, "summary"),
    ("/v2/scrape", {"url": "https://example.com", "formats": [{"type": "question", "question": "q"}]}, "question"),
    ("/v2/scrape", {"url": "https://example.com", "formats": [{"type": "changeTracking", "modes": ["other"]}]}, "changeTracking"),
    ("/v2/scrape", {"url": "https://example.com", "formats": ["branding"]}, "branding"),
    ("/v2/scrape", {"url": "https://example.com", "formats": [{"type": "markdown", "sourcePreference": ["markdown-direct"]}]}, "sourcePreference"),
    ("/v2/scrape", {"url": "https://example.com", "formats": [{"type": "images", "detailed": True}]}, "detailed"),
    ("/v2/scrape", {"url": "https://example.com", "formats": [{"type": "screenshot", "format": "jpeg"}]}, "format"),
    ("/v2/scrape", {"url": "https://example.com", "profile": {"name": "p1"}}, "profile"),
    ("/v2/scrape", {"url": "https://example.com", "skipTlsVerification": True}, "skipTlsVerification"),
    ("/v2/scrape", {"url": "https://example.com", "zeroDataRetention": True}, "zeroDataRetention"),
    ("/v2/scrape", {"url": "https://example.com", "onlyCleanContent": True}, "onlyCleanContent"),
    ("/v2/scrape", {"url": "https://example.com", "lockdown": True}, "lockdown"),
    ("/v2/scrape", {"url": "https://example.com", "webBotAuth": True}, "webBotAuth"),
    ("/v2/scrape", {"url": "https://example.com", "checkPromptInjection": True}, "checkPromptInjection"),
    ("/v2/scrape", {"url": "https://example.com", "redactPII": True}, "redactPII"),
    ("/v2/scrape", {"url": "https://example.com", "storeInCache": "no"}, "storeInCache"),
    ("/v2/crawl", {"url": "https://example.com", "scrapeOptions": {"storeInCache": False}}, "storeInCache"),
    ("/v2/batch/scrape", {"urls": ["https://example.com"], "storeInCache": False}, "storeInCache"),
    ("/v2/scrape", {"url": "https://example.com", "includeFrames": "all"}, "includeFrames"),
    ("/v2/scrape", {"url": "https://example.com", "blockAds": False}, "blockAds"),
    ("/v2/scrape", {"url": "https://example.com", "dismissCookies": True}, "dismissCookies"),
    ("/v2/scrape", {"url": "https://example.com", "dismissPopups": True}, "dismissPopups"),
    ("/v2/scrape", {"url": "https://example.com", "viewport": {"width": 800, "height": 600}}, "viewport"),
    ("/v2/scrape", {"url": "https://example.com", "colorScheme": "dark"}, "colorScheme"),
    ("/v2/scrape", {"url": "https://example.com", "timeoutBehavior": "return-partial"}, "timeoutBehavior"),
    ("/v2/scrape", {"url": "https://example.com", "alexandria": {"tools": []}}, "alexandria"),
    ("/v2/scrape", {"url": "https://example.com", "domainTools": True}, "domainTools"),
    ("/v2/scrape", {"url": "https://example.com", "toolDetail": "full"}, "toolDetail"),
    ("/v2/scrape", {"url": "https://example.com", "parsers": ["image"]}, "parsers.image"),
    ("/v2/scrape", {"url": "https://example.com", "parsers": [{"type": "pdf", "mode": "ocr"}]}, "mode"),
    ("/v2/scrape", {"url": "https://example.com", "parsers": []}, "parsers"),
    ("/v2/scrape", {"url": "https://example.com", "waitFor": True}, "waitFor"),
    ("/v2/scrape", {"url": "https://example.com", "waitFor": 30001}, "waitFor"),
    ("/v2/scrape", {"url": "https://example.com", "includeTags": ["[invalid"]}, "includeTags"),
    ("/v2/scrape", {"url": "https://example.com", "noSuchField": 123}, "noSuchField"),
    ("/v2/crawl", {"url": "https://example.com", "ignoreRobotsTxt": True}, "ignoreRobotsTxt"),
    ("/v2/crawl", {"url": "https://example.com", "robotsUserAgent": "OtherBot"}, "robotsUserAgent"),
    ("/v2/crawl", {"url": "https://example.com", "prompt": "crawl docs"}, "prompt"),
    ("/v2/crawl", {"url": "https://example.com", "zeroDataRetention": True}, "zeroDataRetention"),
    ("/v2/crawl", {"url": "https://example.com", "scrapeOptions": {"minAge": 1}}, "minAge"),
    ("/v2/crawl", {"url": "https://example.com", "excludePaths": ["[bad"]}, "excludePaths"),
    ("/v2/batch/scrape", {"urls": ["https://example.com"], "zeroDataRetention": True}, "zeroDataRetention"),
    ("/v2/batch/scrape", {"urls": ["https://example.com"], "headers": {"X-A": "1"}}, "headers"),
    ("/v2/map", {"url": "https://example.com", "location": {"country": "US"}}, "location"),
    ("/v2/search", {"query": "test", "sources": ["news"]}, "sources"),
    ("/v2/search", {"query": "test", "lane": "ultra"}, "lane"),
    ("/v2/search", {"query": "test", "categories": ["research"]}, "categories"),
    ("/v2/search", {"query": "test", "date": {"from": "2025-01-01"}}, "date"),
    ("/v2/search", {"query": "test", "tbs": "qdr:d"}, "tbs"),
    ("/v2/search", {"query": "test", "location": "Seoul"}, "location"),
    ("/v2/search", {"query": "test", "country": "KR"}, "country"),
    ("/v2/search", {"query": "test", "safe": True}, "safe"),
    ("/v2/search", {"query": "test", "enterprise": ["zdr"]}, "enterprise"),
    ("/v2/search", {"query": "test", "highlights": {"maxCharacters": 200}}, "highlights"),
    ("/v2/search", {"query": "test", "domainTools": True}, "domainTools"),
    ("/v2/search", {"query": "test", "toolDetail": "full"}, "toolDetail"),
])
def test_unsupported_and_invalid_options_return_400_naming_option(endpoint, payload, expected_name):
    resp = _request(_SHARED_APP, "POST", endpoint, json=payload)
    assert resp.status_code == 400, (endpoint, payload, resp.text)
    body = resp.json()
    assert body["success"] is False
    assert expected_name in body["error"]


def test_documented_defaults_are_accepted():
    app, _, _, _, _ = _build_app()
    resp = _request(app, "POST", "/v2/scrape", json={
        "url": "https://example.com",
        "onlyMainContent": True,
        "onlyCleanContent": False,
        "maxAge": 172800000,
        "waitFor": 0,
        "mobile": False,
        "includeFrames": "auto",
        "skipTlsVerification": False,
        "timeout": 60000,
        "timeoutBehavior": "fail",
        "parsers": ["pdf", "image"],
        "removeBase64Images": True,
        "blockAds": True,
        "proxy": "auto",
        "storeInCache": True,
        "lockdown": False,
        "webBotAuth": False,
        "checkPromptInjection": False,
        "redactPII": False,
        "zeroDataRetention": False,
        "domainTools": False,
    })
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("table", sorted(SURFACE["options"]))
def test_option_tables_cover_every_documented_property(table):
    missing = set(SURFACE["options"][table]) - set(OPTION_TABLES[table])
    assert not missing, f"{table} missing option rules: {sorted(missing)}"


@pytest.mark.parametrize("name", sorted(SURFACE["sdk_calls"]))
def test_plain_calls_of_the_official_sdk_are_accepted(name):
    """The SDK adds its defaults to every call, some of them undocumented (fastMode, deduplicateSimilarURLs)."""
    app, *_ = _build_app()
    call = SURFACE["sdk_calls"][name]
    if call["path"] == "/v2/parse":
        page = "<title>Note</title><article><h1>Note</h1><p>" + "An uploaded paragraph. " * 20 + "</p></article>"
        sent = {"files": {"file": ("a.html", page.encode(), "text/html")},
                "data": {field: json.dumps(value) for field, value in call["body"].items()}}
    else:
        sent = {"json": call["body"]}
    resp = _request(app, "POST", call["path"], **sent)
    assert resp.status_code == 200, resp.text
    assert resp.json()["success"] is True


def test_similar_urls_may_be_kept_apart():
    app, _, manager, *_ = _build_app()
    for sent, expected in (({}, True), ({"deduplicateSimilarURLs": False}, False)):
        resp = _request(app, "POST", "/v2/crawl", json={"url": "https://example.com", **sent})
        assert manager.jobs[resp.json()["id"]].request_obj.deduplicate_similar is expected
    assert _request(app, "POST", "/v2/crawl", json={
        "url": "https://example.com", "deduplicateSimilarURLs": "yes"}).status_code == 400


# ---------------------------------------------------------------------------
# Crawl, Batch Scrape, Paging under appends, Webhooks
# ---------------------------------------------------------------------------

def test_crawl_lifecycle_active_errors_delete_and_uuid_validation():
    app, _, mgr, _, _ = _build_app()
    start = _request(app, "POST", "/v2/crawl", json={
        "url": "https://example.com/docs",
        "includePaths": ["^/docs/"],
        "excludePaths": ["^/docs/private"],
        "maxDiscoveryDepth": 3,
        "sitemap": "include",
        "ignoreQueryParameters": True,
        "regexOnFullURL": False,
        "limit": 50,
        "crawlEntireDomain": False,
        "allowExternalLinks": False,
        "allowSubdomains": False,
        "ignoreRobotsTxt": False,
        "delay": 0.5,
        "maxConcurrency": 2,
    })
    assert start.status_code == 200, start.text
    sbody = start.json()
    assert sbody["success"] is True
    job_id = sbody["id"]
    assert sbody["url"] == f"http://127.0.0.1:8765/v2/crawl/{job_id}"

    # /crawl/active must match before /crawl/{id}.
    active = _request(app, "GET", "/v2/crawl/active")
    assert active.status_code == 200
    assert any(c["id"] == job_id for c in active.json()["crawls"])

    # Paused maps to scraping with an honest warning.
    mgr.set_status(job_id, "paused")
    paused_resp = _request(app, "GET", f"/v2/crawl/{job_id}")
    assert paused_resp.status_code == 200
    assert paused_resp.json()["status"] == "scraping"
    assert "중지" in paused_resp.json()["warning"]

    # Errors include robotsBlocked.
    mgr.jobs[job_id].errs.append(TaskError("https://example.com/robots", "robots_denied", "Disallowed", time.time()))
    mgr.jobs[job_id].errs.append(TaskError("https://example.com/boom", "timeout", "Timed out", time.time()))
    errs = _request(app, "GET", f"/v2/crawl/{job_id}/errors")
    assert errs.status_code == 200
    assert errs.json()["success"] is True
    assert errs.json()["robotsBlocked"] == ["https://example.com/robots"]
    assert len(errs.json()["errors"]) == 2

    cancelled = _request(app, "DELETE", f"/v2/crawl/{job_id}")
    assert cancelled.status_code == 200
    assert cancelled.json() == {"status": "cancelled"}

    # Non-UUID rejected with 400; unknown UUID returns 404.
    assert _request(app, "GET", "/v2/crawl/not-a-uuid").status_code == 400
    assert _request(app, "GET", f"/v2/crawl/{uuid.uuid4()}").status_code == 404
    assert _request(app, "GET", "/v2/crawl/params-preview").status_code == 400

    preview = _request(app, "POST", "/v2/crawl/params-preview", json={"url": "https://example.com", "prompt": "docs"})
    assert preview.status_code == 501
    assert preview.json()["success"] is False
    assert preview.json()["code"] == "NOT_SUPPORTED_YET"


def test_paging_under_appends_and_10mb_cutoff_with_gapped_seq():
    app, _, mgr, _, _ = _build_app()
    start = _request(app, "POST", "/v2/crawl", json={"url": "https://example.com"})
    job_id = start.json()["id"]
    mgr.jobs[job_id].use_gapped_seq = True

    big_text = "x" * (MAX_PAGE_RESPONSE_BYTES // 2 + 1000)
    mgr.append_doc(job_id, {"markdown": big_text, "metadata": {"sourceURL": "https://example.com/1", "statusCode": 200}}, seq=10)
    mgr.append_doc(job_id, {"markdown": big_text, "metadata": {"sourceURL": "https://example.com/2", "statusCode": 200}}, seq=25)

    # Spoofed X-Forwarded-Host must not poison `next`.
    p1 = _request(
        app, "GET", f"/v2/crawl/{job_id}",
        headers={"X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"},
    )
    assert p1.status_code == 200
    b1 = p1.json()
    assert len(b1["data"]) == 1
    assert b1["data"][0]["metadata"]["sourceURL"] == "https://example.com/1"
    assert b1["next"] == f"http://127.0.0.1:8765/v2/crawl/{job_id}?skip=10"
    assert "evil.example" not in b1["next"]

    # Append a third doc before fetching page 2 (simulating concurrent crawl appends).
    mgr.append_doc(job_id, {"markdown": "third", "metadata": {"sourceURL": "https://example.com/3", "statusCode": 200}}, seq=40)
    mgr.set_status(job_id, "completed")

    p2 = _request(app, "GET", f"/v2/crawl/{job_id}?skip=10")
    assert p2.status_code == 200
    b2 = p2.json()
    assert [d["metadata"]["sourceURL"] for d in b2["data"]] == ["https://example.com/2", "https://example.com/3"]
    assert "next" not in b2
    assert b2["status"] == "completed"
    assert "completedAt" in b2
    assert b2["creditsUsed"] == 0


def test_batch_scrape_invalid_urls_and_webhook_integration():
    delivered: list[dict] = []

    def wh_handler(request: httpx.Request) -> httpx.Response:
        delivered.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200)

    async def run():
        svc = FakeService()
        mgr = FakeManager()
        dispatcher = WebhookDispatcher(
            secret="test-secret",
            resolver=svc.fetcher._resolver,
            transport=httpx.MockTransport(wh_handler),
            retry_delays=(0.0,),
        )
        app, _, _, _, router = _build_app(service=svc, manager=mgr, webhook_dispatcher=dispatcher)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8765",
        ) as client:
            # Private webhook destination blocked at registration.
            bad_wh = await client.post("/v2/batch/scrape", json={
                "urls": ["https://example.com/a"],
                "webhook": {"url": "http://127.0.0.1/hook"},
            })
            assert bad_wh.status_code == 400

            # ignoreInvalidURLs=False refuses bad URL.
            strict = await client.post("/v2/batch/scrape", json={
                "urls": ["https://example.com/a", "http://127.0.0.1/secret"],
            })
            assert strict.status_code == 400

            # ignoreInvalidURLs=True skips bad URL and reports invalidURLs.
            ok = await client.post("/v2/batch/scrape", json={
                "urls": ["https://example.com/a", "http://127.0.0.1/secret", "ftp://bad.example"],
                "ignoreInvalidURLs": True,
                "webhook": {
                    "url": "https://hooks.example.com/batch",
                    "headers": {"Authorization": "Bearer secret-header"},
                    "metadata": {"batch": "b1"},
                },
            })
            assert ok.status_code == 200, ok.text
            body = ok.json()
            job_id = body["id"]
            assert body["invalidURLs"] == ["http://127.0.0.1/secret", "ftp://bad.example"]
            # Secret header value must never be stored in JobRecord.request.
            assert "secret-header" not in json.dumps(mgr.jobs[job_id].record.request)

            mgr.append_doc(job_id, {"markdown": "# page 1", "metadata": {"sourceURL": "https://example.com/a", "statusCode": 200}})
            await asyncio.sleep(0.35)
            mgr.set_status(job_id, "completed")
            await asyncio.sleep(0.35)
            await dispatcher.wait_idle(timeout_seconds=3.0)
            await router.webhook_hub.aclose()
            await dispatcher.aclose()

            status = await client.get(f"/v2/batch/scrape/{job_id}")
            assert status.status_code == 200
            assert status.json()["status"] == "completed"
            errs = await client.get(f"/v2/batch/scrape/{job_id}/errors")
            assert errs.status_code == 200
            deleted = await client.delete(f"/v2/batch/scrape/{job_id}")
            assert deleted.status_code == 200
            assert deleted.json() == {"status": "cancelled"}

    asyncio.run(run())
    types = [d["type"] for d in delivered]
    assert types == ["batch_scrape.started", "batch_scrape.page", "batch_scrape.completed"]
    assert all(d["metadata"] == {"batch": "b1"} for d in delivered)


# ---------------------------------------------------------------------------
# Map & Search
# ---------------------------------------------------------------------------

def test_map_options_and_timeout():
    app, _, mgr, _, _ = _build_app()
    mgr.map_warnings = ["partial sitemap"]
    resp = _request(app, "POST", "/v2/map", json={
        "url": "https://example.com",
        "search": "docs",
        "sitemap": "only",
        "ignoreCache": True,
        "limit": 100,
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["links"] == [{"url": "https://example.com/docs", "title": "Docs"}]
    assert body["warning"] == "partial sitemap"
    req, search = mgr.last_map_request
    assert search == "docs"
    assert req.sitemap == "only"
    assert req.allow_subdomains is True  # map default
    assert req.ignore_query_parameters is True  # map default
    assert req.read.max_age_seconds == 0  # ignoreCache=True

    mgr.map_delay = 2.0
    timeout_resp = _request(app, "POST", "/v2/map", json={"url": "https://example.com", "timeout": 1000})
    assert timeout_resp.status_code == 408


def test_search_with_domains_limit_clamp_and_scrape_options():
    app, svc, _, rdr, _ = _build_app()
    rdr.pages["https://b.example/2"] = ReadProblem("blocked", code="robots_denied")
    resp = _request(app, "POST", "/v2/search", json={
        "query": "한국어 검색",
        "limit": 25,
        "includeDomains": ["a.example", "b.example"],
        "excludeDomains": ["skip.example"],
        "ignoreInvalidURLs": True,
        "scrapeOptions": {"formats": ["markdown"]},
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    assert body["creditsUsed"] == 0
    assert svc.search_calls[-1]["limit"] == 20
    assert svc.search_calls[-1]["domains"] == ["a.example", "b.example"]
    web = body["data"]["web"]
    assert len(web) == 2
    assert web[0]["description"] == "첫 번째 설명"
    assert "markdown" in web[0]
    # Second result fails soft with a warning.
    assert "markdown" not in web[1]
    assert "20건" in body["warning"]
    assert "blocked" in body["warning"] or "실패" in body["warning"]

    svc.search_response = {"status": "error", "results": [], "warnings": ["provider down"]}
    err = _request(app, "POST", "/v2/search", json={"query": "fail"})
    assert err.status_code == 500
    assert err.json()["code"] == "SEARCH_FAILED"

    svc.search_response = {"status": "no_results", "results": [], "warnings": []}
    empty = _request(app, "POST", "/v2/search", json={"query": "empty"})
    assert empty.status_code == 200
    assert empty.json()["data"]["web"] == []


# ---------------------------------------------------------------------------
# POST /v2/parse
# ---------------------------------------------------------------------------

def test_parse_pdf_pages_markers_max_pages_and_sanitization():
    app, _, _, _, _ = _build_app(settings=Settings(max_download_bytes=1 * MIB))
    pdf = _make_pdf_bytes(["Hello page one", "Hello page two"])

    resp = _request(
        app,
        "POST",
        "/v2/parse",
        files={"file": ("../../evil/report.pdf", pdf, "application/pdf")},
        data={"options": json.dumps({
            "formats": ["markdown"],
            "parsers": [{"type": "pdf", "mode": "fast", "pages": True, "pageMarkers": True}],
        })},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    data = body["data"]
    assert "Hello page one" in data["markdown"]
    assert "<!-- page 2 -->" in data["markdown"]
    assert len(data["pages"]) == 2
    assert data["metadata"]["sourceFile"] == "report.pdf"
    assert data["metadata"]["numPages"] == 2
    assert data["metadata"]["totalPages"] == 2

    truncated = _request(
        app,
        "POST",
        "/v2/parse",
        files={"file": ("report.pdf", pdf, "application/pdf")},
        data={"options": json.dumps({"parsers": [{"type": "pdf", "maxPages": 1}]})},
    )
    assert truncated.status_code == 200, truncated.text
    assert truncated.json()["data"]["metadata"]["numPages"] == 1
    assert truncated.json()["data"]["metadata"]["totalPages"] == 2


def test_parse_reads_an_uploaded_page_without_an_address():
    app, *_ = _build_app()
    page = ("<html><head><title>메모</title></head><body><nav><a href='/menu'>메뉴</a></nav><article><h1>메모</h1><p>"
            + "올린 문서의 문단입니다. " * 20 + "<a href='notes/next.html'>다음 글</a></p></article></body></html>")
    for name, mime in (("note.html", "application/octet-stream"), ("note", "text/html; charset=utf-8")):
        resp = _request(app, "POST", "/v2/parse", files={"file": (name, page.encode(), mime)})
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert "올린 문서의 문단입니다." in data["markdown"] and "[다음 글](/notes/next.html)" in data["markdown"]
        assert "upload.invalid" not in resp.text and data["metadata"]["title"] == "메모"
    assert _request(app, "POST", "/v2/parse", files={"file": ("a.html", b"\x7fELF\x00\x01", "text/html")}).status_code == 400
    assert _request(app, "POST", "/v2/parse", files={"file": ("a.html", b"", "text/html")}).status_code == 400


def test_parse_rejects_oversize_spoofed_unsupported_and_malformed():
    app, _, _, _, _ = _build_app(settings=Settings(max_download_bytes=1 * MIB, max_document_bytes=1 * MIB))

    oversize = b"%PDF-1.4\n" + b"0" * (1 * MIB + 10)
    assert _request(app, "POST", "/v2/parse", files={"file": ("big.pdf", oversize, "application/pdf")}).status_code == 413

    assert _request(app, "POST", "/v2/parse", files={"file": ("fake.pdf", b"\x7fELFnotapdf", "application/pdf")}).status_code == 400
    assert _request(app, "POST", "/v2/parse", files={"file": ("sheet.xlsx", b"plain", "application/octet-stream")}).status_code == 400
    assert _request(app, "POST", "/v2/parse", files={"file": ("empty.pdf", b"", "application/pdf")}).status_code == 400
    assert _request(app, "POST", "/v2/parse", content=b"not multipart", headers={"content-type": "multipart/form-data; boundary=abc"}).status_code == 400
    assert _request(app, "POST", "/v2/parse", files={"other": ("a.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 400
    assert _request(
        app, "POST", "/v2/parse",
        files={"file": ("a.pdf", _make_pdf_bytes(["ok"]), "application/pdf")},
        data={"options": json.dumps({"parsers": [{"type": "pdf", "maxPages": 301}]})},
    ).status_code == 400


# ---------------------------------------------------------------------------
# Team routes, 501 stubs, malformed JSON, 422->400
# ---------------------------------------------------------------------------

def test_team_routes_honest_local_values():
    app, _, mgr, _, _ = _build_app()
    c1 = _request(app, "POST", "/v2/crawl", json={"url": "https://example.com"}).json()["id"]
    c2 = _request(app, "POST", "/v2/batch/scrape", json={"urls": ["https://example.com"]}).json()["id"]
    mgr.set_status(c2, "paused")

    credit = _request(app, "GET", "/v2/team/credit-usage")
    assert credit.status_code == 200
    assert credit.json() == {
        "success": True,
        "data": {"remainingCredits": 0, "planCredits": 0, "billingPeriodStart": None, "billingPeriodEnd": None},
    }

    token = _request(app, "GET", "/v2/team/token-usage")
    assert token.status_code == 200
    assert token.json() == {
        "success": True,
        "data": {"remainingTokens": 0, "planTokens": 0, "billingPeriodStart": None, "billingPeriodEnd": None},
    }

    queue = _request(app, "GET", "/v2/team/queue-status")
    assert queue.status_code == 200
    assert queue.json() == {
        "success": True,
        "jobsInQueue": 2,
        "activeJobsInQueue": 1,
        "waitingJobsInQueue": 1,
        "maxConcurrency": 6,
        "mostRecentSuccess": None,
    }
    assert c1 != c2


def test_every_unimplemented_documented_route_returns_501():
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_SHARED_APP, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8765",
        ) as client:
            for method, path, _ in DOCUMENTED_UNIMPLEMENTED_ROUTES:
                concrete = path.replace("{jobId}", "1").replace("{id}", "1").replace("{monitorId}", "1")
                concrete = concrete.replace("{checkId}", "1").replace("{sessionId}", "1").replace("{snapshotId}", "1")
                resp = await client.request(method, f"/v2{concrete}")
                assert resp.status_code == 501, (method, path, resp.status_code, resp.text)
                body = resp.json()
                assert body["success"] is False
                assert body["code"] == "NOT_SUPPORTED_YET"
                assert "error" in body

    asyncio.run(run())

    implemented = {
        "GET /monitor", "POST /monitor", "GET /monitor/{monitorId}", "PATCH /monitor/{monitorId}",
        "DELETE /monitor/{monitorId}", "POST /monitor/{monitorId}/run", "GET /monitor/{monitorId}/checks",
        "GET /monitor/{monitorId}/checks/{checkId}",
        "POST /scrape/{jobId}/interact", "DELETE /scrape/{jobId}/interact", "POST /interact", "GET /interact",
        "POST /interact/{sessionId}/execute", "DELETE /interact/{sessionId}",
        "POST /scrape", "POST /crawl", "GET /crawl/active", "GET /crawl/{id}", "DELETE /crawl/{id}",
        "GET /crawl/{id}/errors", "POST /batch/scrape", "GET /batch/scrape/{id}", "DELETE /batch/scrape/{id}",
        "GET /batch/scrape/{id}/errors", "POST /extract", "GET /extract/{id}",
        "POST /agent", "GET /agent", "GET /agent/{jobId}", "DELETE /agent/{jobId}",
        "POST /map", "POST /search", "POST /parse", "GET /parse/formats",
        "GET /team/credit-usage", "GET /team/token-usage", "GET /team/queue-status",
    }
    stubs = {f"{method} {path}" for method, path, _ in DOCUMENTED_UNIMPLEMENTED_ROUTES}
    assert implemented | stubs == set(SURFACE["operations"])
    assert not (implemented & stubs)


def test_malformed_json_oversize_skip_and_unexpected_errors():
    app, _, _, rdr, _ = _build_app()
    assert _request(app, "POST", "/v2/scrape", content=b"{bad", headers={"content-type": "application/json"}).status_code == 400
    assert _request(app, "POST", "/v2/scrape", content=b'{"url":"https://example.com","x":NaN}', headers={"content-type": "application/json"}).status_code == 400
    assert _request(app, "POST", "/v2/scrape", content=b'{"url":"https://a.example","url":"https://b.example"}', headers={"content-type": "application/json"}).status_code == 400
    assert _request(app, "POST", "/v2/scrape", content=b'["not-object"]', headers={"content-type": "application/json"}).status_code == 400
    assert _request(app, "POST", "/v2/scrape", content=b"url=https://example.com", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 400
    assert _request(app, "POST", "/v2/scrape", content=b'{"url":"https://example.com","pad":"' + b"a" * 70_000 + b'"}', headers={"content-type": "application/json"}).status_code == 413
    assert _request(app, "POST", "/v2/scrape", content=b"\xff\xfe", headers={"content-type": "application/json"}).status_code == 400

    # Deep nesting rejected cleanly.
    nested = '{"a":' * 25 + '1' + '}' * 25
    assert _request(app, "POST", "/v2/scrape", content=nested.encode(), headers={"content-type": "application/json"}).status_code == 400

    # Bad skip values return 400.
    cid = _request(app, "POST", "/v2/crawl", json={"url": "https://example.com"}).json()["id"]
    for bad_skip in ("-1", "abc", "1&skip=2", "99999999"):
        assert _request(app, "GET", f"/v2/crawl/{cid}?skip={bad_skip}").status_code == 400

    # Unexpected exception turns into 500 without leaking traceback or message.
    rdr.pages["https://example.com/crash"] = RuntimeError("internal secret db password")
    crash = _request(app, "POST", "/v2/scrape", json={"url": "https://example.com/crash"})
    assert crash.status_code == 500
    assert crash.json()["success"] is False
    assert "secret db password" not in crash.text


def test_v2_route_converts_fastapi_422_to_400_and_excludes_with_main_content():
    app, _, _, rdr, router = _build_app()

    @router.get("/_test_int_param")
    async def _typed(count: int):
        return {"count": count}

    app.include_router(router)
    bad = _request(app, "GET", "/v2/_test_int_param?count=not-an-int")
    assert bad.status_code == 400
    assert bad.json()["success"] is False
    assert bad.json()["code"] == "BAD_REQUEST"

    rdr.pages["https://example.com/article"] = PageRead(
        url="https://example.com/article",
        final_url="https://example.com/article",
        status_code=200,
        title="한국어 기사",
        markdown="fallback",
        raw_html=(
            "<html><head><title>한국어 기사</title></head><body>"
            "<article><h1>제목</h1><p>이것은 본문 문단입니다. 충분히 긴 한국어 설명 문장입니다.</p>"
            "<aside class='sidebar'>제거할 사이드바 내용</aside></article></body></html>"
        ),
    )
    resp = _request(app, "POST", "/v2/scrape", json={
        "url": "https://example.com/article",
        "onlyMainContent": True,
        "excludeTags": [".sidebar"],
    })
    assert resp.status_code == 200
    md = resp.json()["data"]["markdown"]
    assert "본문 문단" in md
    assert "사이드바" not in md


# ---------------------------------------------------------------------------
# Formats made from the page's tree
# ---------------------------------------------------------------------------

_STORY = "도서관은 평일 아홉 시에 문을 열고 저녁 여섯 시에 닫습니다. 열람실은 1층과 2층에 있습니다. " * 6
_PAGE = (f"<html><head><title>안내</title></head><body><nav><a href=/m>차림표</a></nav><article><h1>안내</h1><p>{_STORY}</p>"
         f"<p><img src=/p.jpg alt='열람실'></p><div class='덧붙임'>덧붙이는 글</div><p>{_STORY}</p></article></body></html>")


def _story(url: str = "https://example.com/story", **changes) -> PageRead:
    from local_crawler.extraction import extract_html_page

    known = extract_html_page(_PAGE.encode(), url)
    return PageRead(**{"url": url, "final_url": url, "status_code": 200, "title": "안내", "markdown": known["markdown"],
                       "raw_html": _PAGE, **changes})


def _scrape(app, **options) -> dict:
    resp = _request(app, "POST", "/v2/scrape", json={"url": "https://example.com/story", **options})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_scrape_writes_pictures_unless_told_otherwise():
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/story"] = _story()
    assert "![열람실](https://example.com/p.jpg)" in _scrape(app)["markdown"]
    without = _scrape(app, formats=[{"type": "markdown", "includeImages": False}])["markdown"]
    assert "![" not in without and rdr.calls[-1][1].raw_html is False


def test_pictures_never_change_what_the_reader_said():
    """Reviewed text, and text that only the browser's styles hide, is decided by the reader."""
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/story"] = _story(
        rendered=True, raw_html="<div id=root></div>", html=_PAGE.replace("덧붙이는 글", "흐리게 가린 유료 글"))
    data = _scrape(app)
    assert "유료" not in data["markdown"] and "![" not in data["markdown"] and "그림" in data["warning"]


def test_filters_on_a_rendered_page_read_the_document_of_the_browser():
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/story"] = _story(rendered=True)
    assert _scrape(app, includeTags=[".덧붙임"])["markdown"] == "덧붙이는 글"
    assert [options.mode for _, options in rdr.calls] == ["auto", "dynamic"]


def test_links_can_be_left_out_around_pictures():
    app, _, _, rdr, _ = _build_app()
    raw = _PAGE.replace("<img", "<a href=/big><img").replace("'열람실'>", "'열람실'></a> <a href=/t>더 [보기]</a>")
    rdr.pages["https://example.com/story"] = _story(raw_html=raw)
    markdown = _scrape(app, formats=[{"type": "markdown", "includeLinks": False}], includeTags=["article"])["markdown"]
    assert "\n![열람실](https://example.com/p.jpg) 더 \\[보기\\]\n" in markdown


def test_a_page_with_html_is_remembered_for_max_age():
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/story"] = _story()
    first = _scrape(app)
    assert _scrape(app) == first and len(rdr.calls) == 1
    _scrape(app, maxAge=0)
    assert len(rdr.calls) == 2
    _scrape(app, storeInCache=False, maxAge=0, formats=["html"])
    _scrape(app, formats=["html"])
    assert len(rdr.calls) == 4      # what must not be kept is not remembered either


def test_store_in_cache_false_leaves_nothing_behind(tmp_path):
    from local_crawler.network import FetchResult
    from local_crawler.page_reader import ServicePageReader
    from local_crawler.service import CrawlerService

    service = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path / "inbox"))
    pdf = _make_pdf_bytes(["A page of text in a file. " * 3])

    async def fetch(url, **_):
        return FetchResult(url, pdf, "application/pdf", 200) if url.endswith(".pdf") else FetchResult(
            url, _PAGE.encode(), "text/html; charset=utf-8", 200)

    service.fetcher.fetch = fetch
    app, *_ = _build_app(service=service, reader=ServicePageReader(service))
    file = "https://example.com/file.pdf"
    assert "![열람실]" in _scrape(app, storeInCache=False)["markdown"]
    assert "text in a file" in _scrape(app, url=file, storeInCache=False)["markdown"]
    assert service.archive.get("https://example.com/story", 1e9) is None and service.archive.get(file, 1e9) is None
    assert not list((tmp_path / "originals").rglob("*.pdf"))
    _scrape(app)
    _scrape(app, url=file)
    saved = service.archive.get("https://example.com/story", 1e9)
    assert "![" not in saved["markdown"] and service.archive.get(file, 1e9)
    assert list((tmp_path / "originals").rglob("*.pdf"))


def test_a_selector_that_takes_too_long_is_a_clear_400():
    app, _, _, rdr, _ = _build_app()
    rdr.pages["https://example.com/story"] = _story(raw_html="<body>" + "<p>글</p>" * 20_000)
    resp = _request(app, "POST", "/v2/scrape", json={
        "url": "https://example.com/story", "excludeTags": [",".join(["i~p"] * 50)] * 50})
    assert resp.status_code == 400 and "선택자" in resp.json()["error"]


def test_job_results_follow_the_choices_of_the_job():
    app, _, mgr, *_ = _build_app()
    job = _request(app, "POST", "/v2/crawl", json={"url": "https://example.com", "scrapeOptions": {
        "includeTags": [".덧붙임"], "formats": ["markdown", "html"]}}).json()["id"]
    page = _story()
    doc = {"markdown": page.markdown, "rawHtml": page.raw_html, "html": _PAGE,
           "metadata": {"sourceURL": page.url, "url": page.url, "contentType": "text/html", "statusCode": 200}}
    mgr.append_doc(job, doc)
    mgr.append_doc(job, {**doc, "metadata": {**doc["metadata"], "localCrawler": {"rendered": True}}})
    for _ in range(2):
        chosen, rendered = _request(app, "GET", f"/v2/crawl/{job}").json()["data"]
        assert chosen["markdown"] == "덧붙이는 글" and chosen["html"].count("<div") == 1 and "rawHtml" not in chosen
        assert rendered["markdown"] == page.markdown and "선택자" in rendered["warning"]
