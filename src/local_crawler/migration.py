"""Offline installation checks. Only expected interface names enter the report."""

from __future__ import annotations

from importlib import metadata, util
import re
import sys

from .config import Settings

# Independent of the registration loop so removing a registration fails the check.
REQUIRED_TOOLS = frozenset("""
    scrape_url batch_scrape crawl_docs search_news search_papers search_literature
    resolve_paper read_paper search_web search_filings search_public_documents
    search_primary_sources parse_document search_archive read_archive read_pdf_page
    list_sources discover_resources monitor_news list_news_outlets map_docs query_docs
    export_citations explore_citations research_web read_source_image capture_page
    start_crawl crawl_status cancel_crawl list_crawl_jobs extract_data interact_page
    manage_monitors deep_research
""".split())

# Do not count the documented HTTP 501 stubs as required endpoints.
REQUIRED_ROUTES = frozenset(
    (method, "/v2/" + path)
    for path, methods in {
        "scrape": "POST", "map": "POST", "search": "POST",
        "parse": "POST", "parse/formats": "GET", "extract": "POST", "extract/{id}": "GET",
        "agent": "POST GET", "agent/{jobId}": "GET DELETE",
        "crawl": "POST", "crawl/active": "GET", "crawl/{id}": "GET DELETE", "crawl/{id}/errors": "GET",
        "batch/scrape": "POST", "batch/scrape/{id}": "GET DELETE", "batch/scrape/{id}/errors": "GET",
        "browser": "POST GET", "browser/{session_id}/execute": "POST", "browser/{session_id}": "DELETE",
        "interact": "POST GET", "interact/{session_id}/execute": "POST", "interact/{session_id}": "DELETE",
        "scrape/{session_id}/interact": "POST DELETE",
        "monitor": "POST GET", "monitor/{monitorId}": "GET PATCH DELETE", "monitor/{monitorId}/run": "POST",
        "monitor/{monitorId}/checks": "GET", "monitor/{monitorId}/checks/{checkId}": "GET",
        "team/credit-usage": "GET", "team/token-usage": "GET", "team/queue-status": "GET",
    }.items()
    for method in methods.split()
)

_CORE = """
    fastmcp pydantic_core fastapi uvicorn httpx h2 httpcore sniffio trafilatura
    markdownify markdown_it bs4 lxml ddgs feedparser pypdf pypdfium2 fontTools
    protego dotenv defusedxml cryptography tzlocal
""".split()
if sys.platform == "win32":
    _CORE.append("tzdata")
_EXTRAS = {"browser": ["playwright"], "sheets": ["python_calamine"], "ocr": ["onnxruntime", "cv2", "numpy", "PIL"]}


def _found(name: str) -> bool:
    try:
        return util.find_spec(name) is not None
    except Exception:
        return False


def _sdk() -> dict:
    # Some installations have distribution metadata but no importable module or vice versa.
    versions = {}
    for dist in ("firecrawl-py", "firecrawl"):
        try:
            value = metadata.version(dist)
            if re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}(?:(?:a|b|rc|\.post|\.dev)[0-9]{1,6})?", value):
                versions[dist] = value
        except Exception:
            continue
    return {"module_found": _found("firecrawl"), "versions": versions}


def _configuration(settings: Settings) -> dict:
    try:
        token = settings.require_http_token()
        http = token.isascii() and token.isprintable() and " " not in token
    except ValueError:
        http = False
    return {
        "profile": settings.profile,
        "http_token_ready": http,
        "browser_mode": settings.browser_mode,
        "ddgs_enabled": settings.ddgs_search == "on",
        "keyed_search_providers": list(settings.keyed_search_providers),
        "searxng_configured": bool(settings.searxng_url),
        "openai_web_search_enabled": settings.openai_web_search_active,
        "decisions_enabled": settings.decisions_api_active,
        "llm_enabled": settings.llm == "on",
        "webhook_secret_configured": bool(settings.webhook_secret),
    }


def _coverage(expected, actual) -> dict:
    if actual is None:
        return {"required": len(expected), "registered": None, "missing": None}
    missing = sorted(name if isinstance(name, str) else " ".join(name) for name in expected if name not in actual)
    return {"required": len(expected), "registered": len(expected) - len(missing), "missing": missing}


def check(settings: Settings, *, probe) -> dict:
    fixes, hints = [], []
    try:
        tools, routes = probe()
        if not all(isinstance(items, (set, frozenset)) for items in (tools, routes)):
            raise ValueError
    except Exception:
        tools = routes = None
        fixes.append("설치된 서버의 등록 목록을 확인하지 못했습니다. 임시 폴더 권한과 실행 환경을 확인하세요.")
    mcp = _coverage(REQUIRED_TOOLS, tools)
    v2 = _coverage(REQUIRED_ROUTES, routes)
    if mcp["missing"] or v2["missing"]:
        fixes.append("필수 도구나 경로가 빠졌습니다. 현재 소스에서 다시 설치하고 같은 파이썬으로 실행하세요.")

    python_ok = (3, 11) <= sys.version_info[:2] < (3, 14)
    if not python_ok:
        fixes.append("Python 3.11~3.13 가상 환경을 사용하세요.")
    missing = [name for name in _CORE if not _found(name)]
    if missing:
        fixes.append('필수 모듈을 찾지 못했습니다. 저장소에서 python -m pip install -e "."를 실행하세요.')
    extras = {key: [name for name in names if not _found(name)] for key, names in _EXTRAS.items()}
    for key, modules in extras.items():
        if modules:
            hints.append(f'{key} 기능이 필요하면 저장소에서 python -m pip install -e ".[{key}]"를 실행하세요.')
    config = _configuration(settings)
    if not config["http_token_ready"]:
        hints.append("HTTP에는 예시가 아닌 공백 없는 영문·숫자 등 32자 이상의 MCP_BEARER_TOKEN이 필요합니다.")
    if not settings.browser or extras["browser"]:
        hints.append("화면 작업에는 브라우저와 Playwright를 설치하고 CRAWLER_BROWSER=on으로 설정하세요.")
    if not config["ddgs_enabled"] and not config["searxng_configured"]:
        hints.append("기본 키 없는 웹 검색을 쓰려면 CRAWLER_DDGS_SEARCH=on 또는 SearXNG를 설정하세요.")
    sdk = _sdk()
    if not sdk["module_found"]:
        hints.append("이 환경에서 Firecrawl SDK를 찾지 못했습니다. 로컬 CLI·MCP·직접 HTTP 요청에는 필요 없습니다.")
    return {
        "ok": not fixes, "mcp": mcp, "v2": v2, "configuration": config,
        "python_supported": python_ok, "missing_modules": missing, "optional_missing_modules": extras,
        "firecrawl_sdk": sdk, "fixes": fixes, "optional": hints,
        "scope": "설치된 코드의 필수 등록과 모듈 탐색만 판정합니다. HTTP 사용에는 별도로 인증 설정이 필요합니다.",
        "unchecked": "서버 연결·인증 성공, 옵션별 응답, SDK 호환 실행, 브라우저·OCR 실행, 실웹 품질은 확인하지 않았습니다.",
    }
