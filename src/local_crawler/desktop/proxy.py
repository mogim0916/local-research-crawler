"""An operation allowlist, not a caller-controlled HTTP proxy."""
from __future__ import annotations

import asyncio
import json

import httpx
from pydantic import ValidationError

from .logs import Redactor
from .verified_transport import ProxyError, VerifiedBackendTransport


def _contains_secret_in_value(value: object, redactor: Redactor) -> bool:
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if redactor.contains_secret(current):
                return True
        elif isinstance(current, dict):
            for key, child in current.items():
                if isinstance(key, str) and redactor.contains_secret(key):
                    return True
                if isinstance(child, (str, dict, list, tuple)):
                    stack.append(child)
        elif isinstance(current, (list, tuple)):
            for child in current:
                if isinstance(child, (str, dict, list, tuple)):
                    stack.append(child)
    return False


def _deep_args(params):
    from ..agent_runs import EFFORTS

    if "run_id" in params:
        if not params.keys() - {"run_id", "cancel"} and params["run_id"]:
            return dict(params, wait_seconds=0)
    elif not params.keys() - {"query", "urls", "only_urls", "domains", "language", "effort", "use_model"}:
        effort = params.get("effort", "medium")
        if isinstance(effort, str) and effort in EFFORTS:
            return {**{k: v for k, v in params.items() if k != "effort"}, **EFFORTS[effort], "wait_seconds": 0}
    raise ProxyError("심층 조사 입력 항목을 확인하세요.", 422)


_OPERATIONS = {
    "scrape_url": ("/api/scrape", "ScrapeInput", 180),
    "batch_scrape": ("/api/batch-scrape", "BatchScrapeInput", 90),
    "crawl_docs": ("/api/crawl", "CrawlInput", 600),
    "search_news": ("/api/news", "NewsInput", 90),
    "manage_monitors": ("/api/monitors", "MonitorInput", 630),
    "monitor_news": ("/api/news/monitor", "MonitorNewsInput", 120),
    "list_news_outlets": ("/api/news/outlets", "NewsOutletsInput", 15),
    "search_papers": ("/api/papers", "PaperInput", 90),
    "search_literature": ("/api/literature/search", "LiteratureInput", 90),
    "resolve_paper": ("/api/literature/resolve", "ResolveInput", 60),
    "read_paper": ("/api/literature/read", "ReadPaperInput", 180),
    "search_web": ("/api/web/search", "WebInput", 90),
    "research_web": ("/api/web/research", "ResearchWebInput", 180),
    "deep_research": ("/api/deep-research", "DeepResearchInput", 15),
    "search_filings": ("/api/filings/search", "FilingsInput", 90),
    "search_public_documents": ("/api/public-documents/search", "PublicDocumentsInput", 90),
    "search_primary_sources": ("/api/primary-sources/search", "PrimarySourcesInput", 90),
    "parse_document": ("/api/document", "DocumentInput", 180),
    "search_archive": ("/api/archive/search", "ArchiveInput", 15),
    "read_archive": ("/api/archive/read", "ReadInput", 15),
    "read_pdf_page": ("/api/archive/pdf-page", "PDFPageInput", 30),
    "list_sources": ("/api/sources", "SourcesInput", 15),
    "discover_resources": ("/api/resources", "ResourcesInput", 120),
    "map_docs": ("/api/docs/map", "DocsMapInput", 120),
    "query_docs": ("/api/docs/query", "DocsQueryInput", 120),
    "export_citations": ("/api/citations/export", "CitationExportInput", 120),
    "explore_citations": ("/api/citations/explore", "CitationExploreInput", 120),
    "extract_data": ("/api/extract-data", "ExtractDataInput", 320),
    "start_crawl": ("/api/crawl-jobs/start", "StartCrawlInput", 60),
    "crawl_status": ("/api/crawl-jobs/status", "CrawlStatusInput", 30),
    "cancel_crawl": ("/api/crawl-jobs/cancel", "CancelCrawlInput", 30),
    "list_crawl_jobs": ("/api/crawl-jobs/list", "ListCrawlJobsInput", 15),
    "crawl_documents": ("/api/crawl-jobs/documents", "CrawlDocumentsInput", 60),
    "crawl_page": ("/api/crawl-jobs/page", "CrawlPageInput", 30),
}


class OperationProxy:
    def __init__(self, port: int, token: str, redactor, *, transport=None,
                 identity=None, connection_state=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid backend port")
        self.base = f"http://127.0.0.1:{port}"
        self.redactor = redactor
        if identity is not None:
            if transport is not None:
                raise ValueError("Verified backend transport cannot be replaced")
            transport = VerifiedBackendTransport(port, identity, connection_state)
        self.client = httpx.AsyncClient(
            base_url=self.base, trust_env=False, follow_redirects=False, transport=transport,
            limits=httpx.Limits(max_connections=6, max_keepalive_connections=6),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                     "Accept": "application/json"})

    async def call(self, operation: str, params: dict) -> tuple[object, int]:
        # Defer loading server models until the first operation.
        from .. import server

        spec = _OPERATIONS.get(operation)
        if spec is None or operation not in (*server.TOOL_NAMES, *server.APP_OPERATIONS):
            raise ProxyError("지원하지 않는 작업입니다.", 404)
        path, model_name, seconds = spec
        model = getattr(server, model_name)
        deep = operation == "deep_research"
        try:
            arguments = model.model_validate(_deep_args(params) if deep else params).model_dump(exclude_unset=deep)
        except ValidationError as exc:
            # Pydantic's error dictionaries can echo sensitive user input.
            fields = sorted({str(e["loc"][0]) if str(e["loc"][0]) in model.model_fields
                             else "추가 입력" for e in exc.errors() if e.get("loc")})
            raise ProxyError("입력 항목을 확인하세요: " + ", ".join(fields), 422) from None
        expected = arguments.get("expected_content_sha256") if operation == "read_archive" else None
        if operation == "read_archive" and expected is None:
            # A previous backend may reject unknown parameters, even when null.
            arguments.pop("expected_content_sha256", None)
        try:
            async with asyncio.timeout(seconds):
                async with self.client.stream("POST", path, json=arguments,
                                              timeout=httpx.Timeout(seconds, connect=3, pool=3)) as response:
                    if 300 <= response.status_code < 400:
                        raise ProxyError("백엔드의 주소 이동 응답을 거부했습니다.")
                    if response.status_code in {401, 403}:
                        raise ProxyError("백엔드 인증을 다시 확인해야 합니다. 앱을 종료하고 다시 여세요.", 502)
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > 4 * 1024 * 1024:
                            raise ProxyError("도구 응답이 표시 한도를 넘었습니다.")
                    raw_text = content.decode("utf-8")
                    result = json.loads(raw_text)
                    if expected is not None and response.is_success and (
                        not isinstance(result, dict) or result.get("content_sha256") != expected
                    ):
                        raise ProxyError("요청한 보관본과 같은 추출문인지 확인할 수 없어 표시하지 않았습니다.")
                    if isinstance(self.redactor, Redactor):
                        if self.redactor.values and (
                            self.redactor.contains_secret(raw_text)
                            or ("\\" in raw_text and _contains_secret_in_value(result, self.redactor))
                        ):
                            raise ProxyError("응답에 보호 대상 설정값이 포함돼 표시하지 않았습니다.")
                    elif self.redactor.contains_secret(json.dumps(result, ensure_ascii=False)):
                        raise ProxyError("응답에 보호 대상 설정값이 포함돼 표시하지 않았습니다.")
                    return result, response.status_code
        except (TimeoutError, httpx.TimeoutException):
            raise ProxyError("표시 대기 시간이 지났습니다. 서버 작업은 계속될 수 있습니다.", 504) from None
        except (httpx.HTTPError, UnicodeError, json.JSONDecodeError, RecursionError):
            raise ProxyError("백엔드 응답을 읽을 수 없습니다. 앱 상태를 확인하세요.") from None

    async def aclose(self):
        await self.client.aclose()
