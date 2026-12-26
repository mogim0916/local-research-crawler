"""Crawl-job operations shared by MCP tools, REST, the CLI and the web app.

Everything goes through the CrawlManager contract; the engine itself lives elsewhere. Page text, titles and
addresses are untrusted data and are only ever bounded and passed along.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import re
import time
import uuid
from collections import Counter
from functools import wraps
from pathlib import Path
from typing import Any, Literal

from .crawl_contract import (ACTIVE, MAX_DISCOVERY_DEPTH, MAX_JOB_PAGES, CrawlManager, CrawlRequest, JobRecord,
                             ReadOptions)
from .urls import normalize_url

__all__ = ["CrawlTools", "build_manager", "export_job", "safe_name", "MAX_ANSWER_BYTES"]

MAX_ANSWER_BYTES = 48 * 1024            # compact answers for AI clients
MAX_DOCUMENT_ANSWER_BYTES = 3 * 1024 * 1024   # app and export pages; the desktop proxy stops at 4 MiB
DEFAULT_LIMIT = 100                     # deliberately below the contract's 10,000: an accident stays small
MAX_PATTERNS, MAX_PATTERN_CHARS, MAX_URL_CHARS = 50, 500, 4096
_log = logging.getLogger("local_crawler.crawl_tools")

# HTTP status of each stable error code.
ERROR_STATUS = {"invalid_request": 400, "job_not_found": 404, "page_not_found": 404,
                "unavailable": 503, "internal": 500}

_STATUS_KO = {"scraping": "수집 중", "paused": "일시 중지(다시 시작 대기)", "completed": "완료",
              "failed": "실패", "cancelled": "취소됨"}
_ERROR_KO = {
    "robots_denied": "robots.txt가 읽기를 허용하지 않음", "not_public": "공개 인터넷 주소가 아님",
    "dns": "주소(DNS)를 찾지 못함", "tls": "보안 연결(TLS) 확인 실패", "timeout": "응답 시간 초과",
    "network": "네트워크 연결 실패", "http_error": "사이트가 오류 응답을 보냄", "too_large": "크기 한도 초과",
    "unsupported": "지원하지 않는 형식", "login": "로그인이 필요함(우회하지 않음)",
    "challenge": "자동 접근 확인 화면(풀거나 우회하지 않음)", "empty": "읽을 본문이 없음",
    "out_of_scope": "수집 범위 밖으로 이동함", "internal": "내부 처리 오류",
}
# Reason keys belong to the engine; unknown ones are shown as they are rather than guessed.
_NOTE_KO = {
    "model_budget": "오늘 모델 사용 한도에 도달해 이후 페이지는 모델 없이 읽음",
    "duplicate": "같은 내용의 페이지", "duplicate_url": "같은 주소", "duplicate_content": "같은 내용의 페이지",
    "out_of_scope": "수집 범위 밖", "excluded": "제외 조건", "exclude_paths": "제외 조건",
    "not_included": "포함 조건에 없음", "include_paths": "포함 조건에 없음", "robots_denied": "robots.txt 제한",
    "limit": "최대 페이지 수 도달", "page_limit": "최대 페이지 수 도달", "depth": "깊이 제한",
    "max_depth": "깊이 제한", "trap": "반복 주소 함정 의심", "external": "외부 사이트",
    "subdomain": "다른 하위 도메인", "cancelled": "취소되어 읽지 않음", "not_modified": "바뀌지 않아 건너뜀",
    "sitemap_truncated": "사이트맵을 일부만 확인함", "sitemap_warning": "사이트맵 경고",
    "sitemap_fetch_failed": "사이트맵을 읽지 못함", "sitemap_empty": "사이트맵에 주소가 없음",
    "unchanged": "바뀌지 않아 건너뜀", "external_host": "외부 사이트", "outside_path": "시작 경로 밖",
    "limit_reached": "최대 페이지 수에 걸려 읽지 않음", "duplicate_in_page": "한 페이지 안의 반복 링크",
    "nofollow": "사이트가 따라가지 말라고 한 링크", "noindex": "검색 제외 표시가 있는 페이지",
    "binary_file": "이미지·압축 등 글이 아닌 파일", "action_link": "로그아웃·장바구니 등 동작 링크",
    "duplicate_view": "인쇄·공유용 같은 페이지", "calendar_range": "끝없는 달력 주소",
    "repeating_path": "반복 주소 함정 의심", "too_many_query_combinations": "검색 조건 조합이 너무 많음",
    "too_many_sort_orders": "정렬만 다른 주소", "non_public": "공개 인터넷 주소가 아님",
    "redirect_out_of_scope": "수집 범위 밖으로 이동함",
    "robots_crawl_delay_capped": "사이트가 요청한 간격이 길어 상한을 적용함",
    "host_circuit_opened": "연결 실패가 이어져 잠시 쉼", "host_circuit_aborted": "연결이 안 되어 포기한 주소",
    "unsupported_scheme": "웹 주소가 아닌 링크", "different_port": "다른 포트",
}


class _Problem(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _failure(code: str, message: str) -> dict[str, Any]:
    return {"error": message, "code": code}


def _guarded(method):
    """Turn every failure into one stable shape; never echo unexpected exception text."""
    @wraps(method)
    async def call(self, *args, **kwargs):
        try:
            if self.manager is None:
                raise _Problem("unavailable", "이 실행 환경에서는 사이트 수집 작업 기능을 사용할 수 없습니다.")
            return await method(self, *args, **kwargs)
        except _Problem as exc:
            return _failure(exc.code, str(exc))
        except Exception as exc:
            _log.warning("crawl_operation_failed type=%s", type(exc).__name__)
            return _failure("internal", "작업을 처리하지 못했습니다. 로그를 확인한 뒤 다시 시도하세요.")

    return call


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8", "replace"))


def _clean(value: Any, limit: int) -> str:
    """Bounded one-line text. Lone surrogates from broken pages must not break the JSON reply."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value[:limit * 4].split())
    text = text.encode("utf-8", "replace").decode("utf-8")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _sound(value: Any) -> str:
    return value.encode("utf-8", "replace").decode("utf-8") if isinstance(value, str) else ""


def _field(document: Any, *names: str) -> Any:
    """Read a value from a stored document or its Firecrawl-style metadata."""
    if not isinstance(document, dict) and not hasattr(document, "get"):
        return None
    metadata = document.get("metadata")
    for source in (document, metadata if hasattr(metadata, "get") else {}):
        for name in names:
            if source.get(name) not in (None, ""):
                return source.get(name)
    return None


def _document_url(document: Any) -> str:
    return _sound(_field(document, "url", "sourceURL", "source_url", "final_url"))


def _row(document: Any, excerpt: bool = True) -> dict[str, Any]:
    markdown = _field(document, "markdown")
    markdown = markdown if isinstance(markdown, str) else ""
    row = {"title": _clean(_field(document, "title"), 200), "url": _clean(_document_url(document), 2048),
           "chars": len(markdown)}
    if excerpt:
        row["excerpt"] = _clean(markdown, 300)
    return row


def _job_id(value: Any) -> str:
    try:
        if not isinstance(value, str) or len(value) > 64:
            raise ValueError
        return str(uuid.UUID(value.strip()))
    except ValueError:
        raise _Problem("invalid_request", "job_id는 start_crawl이 돌려준 작업 번호(UUID)여야 합니다.") from None


def _integer(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise _Problem("invalid_request", f"{name}은(는) {low}~{high} 사이의 정수여야 합니다.")
    return value


def _url(value: Any, label: str) -> str:
    bad = _Problem("invalid_request", f"{label}: http:// 또는 https://로 시작하는 공개 주소를 입력하세요. "
                                      "계정 정보가 담긴 주소는 사용할 수 없습니다.")
    if not isinstance(value, str):
        raise bad
    text = value.strip()
    if not text or len(text) > MAX_URL_CHARS or any(ord(c) < 33 or 0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise bad
    try:
        normalize_url(text)          # refuse what could not be read; the job keeps the address as typed
    except ValueError:
        raise bad from None
    return text


def _patterns(values: Any, name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if not isinstance(values, (list, tuple)) or len(values) > MAX_PATTERNS:
        raise _Problem("invalid_request", f"{name}은(는) 정규식 최대 {MAX_PATTERNS}개의 목록이어야 합니다.")
    for value in values:
        if not isinstance(value, str) or not value or len(value) > MAX_PATTERN_CHARS:
            raise _Problem("invalid_request", f"{name}의 정규식은 1~{MAX_PATTERN_CHARS}자여야 합니다.")
        try:
            re.compile(value)
        except (re.error, RecursionError, OverflowError):
            raise _Problem("invalid_request", f"{name}에 올바르지 않은 정규식이 있습니다: {_clean(value, 80)}") from None
    return tuple(values)


def _counts(job: JobRecord) -> dict[str, int]:
    c = job.counts
    return {"total": c.total, "queued": c.queued, "reading": c.leased, "completed": c.completed,
            "failed": c.failed, "skipped": c.skipped}


def _job(job: JobRecord) -> dict[str, Any]:
    request = job.request if hasattr(job.request, "get") else {}
    urls = request.get("urls") or []
    return {"job_id": job.id, "kind": job.kind, "status": job.status,
            "status_label": _STATUS_KO.get(job.status, job.status),
            "start_url": _clean(urls[0] if urls else "", 500), "url_count": len(urls),
            "counts": _counts(job), "created_at": job.created_at, "updated_at": job.updated_at,
            "expires_at": job.expires_at}


def _progress(job: JobRecord) -> str:
    c = job.counts
    text = (f"{_STATUS_KO.get(job.status, job.status)} · 읽음 {c.completed}건 · 실패 {c.failed}건 · "
            f"건너뜀 {c.skipped}건 · 대기 {c.queued + c.leased}건 (발견 {c.total}건)")
    if job.status in ACTIVE:
        return text + f". 진행 상황은 crawl_status(job_id=\"{job.id}\")로 확인하세요."
    return text + ". 지금까지의 결과가 전부이며, 사이트 전체를 읽었다는 뜻은 아닙니다."


class CrawlTools:
    def __init__(self, manager: CrawlManager | None, *, ttl_seconds: float = 24 * 3600):
        self.manager = manager
        self.ttl_seconds = float(ttl_seconds)

    async def _record(self, job_id: str) -> JobRecord:
        job = await self.manager.status(job_id)
        if job is None:
            raise _Problem("job_not_found", "작업을 찾을 수 없습니다. 번호를 확인하세요. 보관 기간이 지났을 수 있습니다.")
        return job

    @_guarded
    async def extract_data(self, *, urls: list[str], schema: dict | None = None, prompt: str = "",
                           system_prompt: str = "", max_seconds: float = 45) -> dict:
        """공개 주소 1~10개(경로 아래는 /*)에서 값을 찾아 근거와 함께 돌려주며, null은 원문에서 확인하지 못한 값입니다.
        missing에 필드별 이유가 나오고, 기다리는 시간이 지나면 job_id로 crawl_status에서 결과를 확인할 수 있습니다.
        """
        from .extraction_job import extract_request

        if not isinstance(urls, list) or not 1 <= len(urls) <= 10:
            raise _Problem("invalid_request", "urls에 추출할 주소를 1~10개 넣어 주세요.")
        if type(max_seconds) not in (int, float) or not 0 <= max_seconds <= 300:
            raise _Problem("invalid_request", "max_seconds는 0~300초여야 합니다.")
        deadline = time.monotonic() + max_seconds
        try:
            request = extract_request(
                [_url(url, f"urls[{i}]") for i, url in enumerate(urls)], schema=schema, prompt=prompt,
                system_prompt=system_prompt, partial=True, ttl_seconds=self.ttl_seconds)
            job = await self.manager.start(request)
        except ValueError as exc:
            raise _Problem("invalid_request", str(exc)) from None
        if max_seconds and job.status in ACTIVE:
            await self.manager.wait(job.id, max(0, deadline - time.monotonic()))
        return await self.crawl_status(job_id=job.id, limit=0)

    @_guarded
    async def start_crawl(
        self, *, url: str | None = None, urls: list[str] | None = None,
        include_paths: list[str] | None = None, exclude_paths: list[str] | None = None,
        regex_on_full_url: bool = False, limit: int | None = None, max_discovery_depth: int | None = None,
        crawl_entire_domain: bool = False, allow_subdomains: bool = False, allow_external_links: bool = False,
        ignore_query_parameters: bool = False, sitemap: Literal["include", "skip", "only"] = "include",
        incremental: bool = False, delay_seconds: float | None = None, max_concurrency: int | None = None,
        mode: Literal["auto", "static", "dynamic"] = "auto",
    ) -> dict:
        """Start a background job that reads a whole site (url) or a given list of URLs (urls).

        Use this instead of crawl_docs for more than 50 pages, whole sites, sitemaps, regular-expression
        path filters, or work that should survive a restart. crawl_docs stays better for a quick, small
        documentation read whose text you need in the same answer. Returns a job_id at once: poll
        crawl_status, stop with cancel_crawl. include_paths/exclude_paths are regular expressions on the
        path (exclusions win). robots.txt is obeyed; logins and bot challenges are reported, not bypassed.
        """
        if (url is None) == (urls is None):
            raise _Problem("invalid_request", "url(사이트 수집)과 urls(주소 목록) 중 하나만 지정하세요.")
        include = _patterns(include_paths, "include_paths")
        exclude = _patterns(exclude_paths, "exclude_paths")
        if limit is not None:
            _integer(limit, "limit", 1, MAX_JOB_PAGES)
        if max_discovery_depth is not None:
            _integer(max_discovery_depth, "max_discovery_depth", 0, MAX_DISCOVERY_DEPTH)
        if max_concurrency is not None:
            _integer(max_concurrency, "max_concurrency", 1, 64)
        if delay_seconds is not None and (type(delay_seconds) not in (int, float) or not 0 <= delay_seconds <= 60):
            raise _Problem("invalid_request", "delay_seconds는 0~60초여야 합니다.")
        if sitemap not in ("include", "skip", "only") or mode not in ("auto", "static", "dynamic"):
            raise _Problem("invalid_request", "sitemap 또는 mode 값을 확인하세요.")
        if urls is None:
            kind, targets = "crawl", (_url(url, "url"),)
            limit = DEFAULT_LIMIT if limit is None else limit
        else:
            if not isinstance(urls, (list, tuple)) or not 1 <= len(urls) <= MAX_JOB_PAGES:
                raise _Problem("invalid_request", f"urls는 1~{MAX_JOB_PAGES}개의 주소 목록이어야 합니다.")
            if (include or exclude or regex_on_full_url or max_discovery_depth is not None or crawl_entire_domain
                    or allow_subdomains or allow_external_links or sitemap == "only"):
                raise _Problem("invalid_request", "주소 목록(urls)에는 링크 탐색 조건을 함께 쓸 수 없습니다.")
            kind = "batch"
            targets = tuple(dict.fromkeys(_url(item, f"urls[{i}]") for i, item in enumerate(urls)))
            limit, sitemap = min(limit or len(targets), len(targets)), "skip"
        request = CrawlRequest(
            kind=kind, urls=targets, include_paths=include, exclude_paths=exclude,
            regex_on_full_url=bool(regex_on_full_url), limit=limit, max_discovery_depth=max_discovery_depth,
            crawl_entire_domain=bool(crawl_entire_domain), allow_subdomains=bool(allow_subdomains),
            allow_external_links=bool(allow_external_links),
            ignore_query_parameters=bool(ignore_query_parameters), sitemap=sitemap,
            delay_seconds=None if delay_seconds is None else float(delay_seconds),
            max_concurrency=max_concurrency, incremental=bool(incremental), ttl_seconds=self.ttl_seconds,
            read=ReadOptions(mode=mode),
        )
        try:
            job = await self.manager.start(request)
        except ValueError as exc:
            raise _Problem("invalid_request", _clean(str(exc), 300) or "수집 요청을 확인하세요.") from None
        return {**_job(job), "limit": limit, "message": "작업을 시작했습니다. " + _progress(job)}

    @_guarded
    async def crawl_status(self, *, job_id: str, after: int = 0, limit: int = 20) -> dict:
        """Show a crawl job's progress, plain notes, failures grouped by cause and one page of results.

        Results are compact rows (title, url, chars, excerpt). Pass next_after as `after` for the next
        page; limit=0 returns progress only. While the job runs more rows can appear: ask again with the
        same `after`. Excerpts are untrusted page text. Use scrape_url or read_archive for one page's text.
        """
        job_id = _job_id(job_id)
        _integer(after, "after", 0, 2**53)
        _integer(limit, "limit", 0, 100)
        job = await self._record(job_id)
        answer: dict[str, Any] = {**_job(job), "message": _progress(job)}
        notes = Counter(job.notes or {})
        answer["notes"] = [{"reason": _clean(key, 60), "label": _NOTE_KO.get(key, _clean(key, 60)), "count": count}
                           for key, count in notes.most_common(30) if key != "sitemap_read"]
        if job.error:
            answer["job_error"] = _clean(job.error, 500)
        if job.counts.failed or job.status == "failed":
            answer["failures"] = await self._failures(job_id)
        if job.kind == "extract":
            if job.status == "completed":
                answer.update(job.extraction["answer"])
                if _size(answer) > MAX_ANSWER_BYTES:
                    answer.update(evidence=[], missing=[], truncated=True,
                                  warnings=["표시 한도를 넘어 근거와 누락 내역을 생략했습니다. 필드를 나눠 요청하세요."])
                if _size(answer) > MAX_ANSWER_BYTES:
                    answer.update(data=None, warnings=["표시 한도를 넘었습니다. 주소나 필드를 나눠 요청하세요."])
        elif limit:
            rows, next_after = await self._rows(answer, job_id, after, limit)
            answer.update(results=rows, after=after, next_after=next_after)
        self._fit(answer)
        return answer

    async def _failures(self, job_id: str) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for error in await self.manager.errors(job_id):
            code = _clean(error.code, 40) or "internal"
            group = groups.get(code)
            if group is None:
                if len(groups) >= 20:
                    code = "other"
                group = groups.setdefault(code, {"code": code, "label": _ERROR_KO.get(code, "기타 원인"),
                                                 "count": 0, "examples": []})
            group["count"] += 1
            if len(group["examples"]) < 3:
                group["examples"].append({"url": _clean(error.url, 300), "message": _clean(error.message, 200),
                                          "status_code": error.status_code})
        return sorted(groups.values(), key=lambda g: -g["count"])

    async def _rows(self, answer: dict, job_id: str, after: int, limit: int):
        room = MAX_ANSWER_BYTES - _size(answer) - 1024
        while True:
            page = await self.manager.results(job_id, after=after, limit=limit)
            rows = [_row(document) for document in page.documents]
            # Asking for fewer keeps next_after truthful; cutting rows here would silently skip pages.
            if _size(rows) <= room or limit <= 1:
                return rows, page.next_after
            limit = max(1, min(limit, len(rows)) // 2)

    def _fit(self, answer: dict) -> None:
        """Last guard for the answer cap: give up detail, never the counts or the cursor."""
        if _size(answer) > MAX_ANSWER_BYTES:
            for group in answer.get("failures", []):
                group["examples"] = group["examples"][:1]
            answer["notes"] = answer["notes"][:10]
            answer["truncated"] = True
        if _size(answer) > MAX_ANSWER_BYTES:
            for row in answer.get("results", []):
                row.pop("excerpt", None)
                row["url"] = row["url"][:600]
        if _size(answer) > MAX_ANSWER_BYTES:
            for group in answer.get("failures", []):
                group["examples"] = []

    @_guarded
    async def cancel_crawl(self, *, job_id: str) -> dict:
        """Stop a crawl job. Pages already read stay available. Safe to call again."""
        job_id = _job_id(job_id)
        before = await self._record(job_id)
        job = await self.manager.cancel(job_id)
        if job is None:
            raise _Problem("job_not_found", "작업을 찾을 수 없습니다.")
        if before.status not in ACTIVE:
            message = f"이미 {_STATUS_KO.get(before.status, before.status)} 상태인 작업입니다. 결과는 그대로 남아 있습니다."
        else:
            message = "취소를 요청했습니다. 지금까지 읽은 결과는 남아 있습니다."
        return {**_job(job), "message": message}

    @_guarded
    async def list_crawl_jobs(self, *, limit: int = 20) -> dict:
        """List crawl jobs that are still kept: running or paused ones first, then the newest finished ones."""
        _integer(limit, "limit", 1, 100)
        jobs = {job.id: job for job in await self.manager.active()}
        jobs.update((job.id, job) for job in await self.manager.recent(limit + 1))
        ordered = sorted(jobs.values(), key=lambda j: (j.status not in ACTIVE, -j.created_at))
        answer = {"jobs": [_job(job) for job in ordered[:limit]], "total_listed": min(len(ordered), limit),
                  "more": len(ordered) > limit,
                  "message": "진행 중인 작업과 최근 작업입니다. 보관 기간이 지난 작업은 목록에 없습니다."}
        while _size(answer) > MAX_ANSWER_BYTES and answer["jobs"]:
            answer["jobs"].pop()
            answer.update(total_listed=len(answer["jobs"]), more=True)
        return answer

    @_guarded
    async def crawl_documents(self, *, job_id: str, after: int = 0, limit: int = 50) -> dict:
        """One bounded page of stored documents, for export. Not an MCP tool: too large for a model."""
        job_id = _job_id(job_id)
        _integer(after, "after", 0, 2**53)
        _integer(limit, "limit", 1, 100)
        job = await self._record(job_id)
        while True:
            page = await self.manager.results(job_id, after=after, limit=limit)
            documents = [self._export_document(document) for document in page.documents]
            if _size(documents) <= MAX_DOCUMENT_ANSWER_BYTES or limit <= 1:
                break
            limit = max(1, min(limit, len(documents)) // 2)
        if documents and _size(documents) > MAX_DOCUMENT_ANSWER_BYTES:
            documents = [{**documents[0], "markdown": documents[0]["markdown"][:500_000], "truncated": True}]
        return {"job_id": job_id, "status": job.status, "documents": documents, "next_after": page.next_after}

    @staticmethod
    def _export_document(document: Any) -> dict[str, Any]:
        return {"url": _clean(_document_url(document), MAX_URL_CHARS),
                "title": _clean(_field(document, "title"), 500),
                "markdown": _sound(_field(document, "markdown"))}

    @_guarded
    async def crawl_page(self, *, job_id: str, after: int = 0, index: int = 0, url: str = "",
                         offset: int = 0) -> dict:
        """The text of one saved page, found by its position in a result page. For the app's reader."""
        job_id = _job_id(job_id)
        _integer(after, "after", 0, 2**53)
        _integer(index, "index", 0, 99)
        _integer(offset, "offset", 0, 16 * 1024 * 1024)
        await self._record(job_id)
        cursor, remaining = after, index
        while True:
            page = await self.manager.results(job_id, after=cursor, limit=remaining + 1)
            if len(page.documents) > remaining:
                document = page.documents[remaining]
                break
            if not page.documents or page.next_after is None or page.next_after <= cursor:
                raise _Problem("page_not_found", "저장된 페이지를 찾을 수 없습니다. 결과 목록을 새로 불러오세요.")
            cursor, remaining = page.next_after, remaining - len(page.documents)
        found = _clean(_document_url(document), 2048)
        if url and url != found:
            raise _Problem("page_not_found", "결과 목록이 바뀌었습니다. 목록을 새로 불러오세요.")
        markdown = _sound(_field(document, "markdown"))
        window = markdown[offset:offset + 40_000]
        end = offset + len(window)
        return {"job_id": job_id, "url": found, "title": _clean(_field(document, "title"), 500),
                "markdown": window, "offset": offset, "total_chars": len(markdown),
                "next": end if end < len(markdown) else None}


def build_manager(settings, service) -> CrawlManager | None:
    """Ask the engine for a manager. None (tools answer "unavailable") when it cannot be provided.

    Contract with crawl_manager: a synchronous `create_manager(settings, service)` that needs no event loop.
    """
    name = __package__ + ".crawl_manager"
    try:
        module = importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            raise
        return None
    factory = getattr(module, "create_manager", None)
    if factory is None:
        _log.warning("crawl_manager_has_no_factory")
        return None
    try:
        return factory(settings, service)
    except Exception as exc:
        # A damaged jobs database must not take the other tools down with it.
        _log.warning("crawl_manager_unavailable type=%s", type(exc).__name__)
        return None


def safe_name(index: int, title: str, url: str) -> str:
    """A file name Windows accepts. The number keeps names unique and never a reserved device name."""
    path = url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1] if isinstance(url, str) else ""
    text = title if isinstance(title, str) and title.strip() else path
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]+', " ", text)
    text = " ".join(text.split())
    # 60 characters of Hangul is 180 bytes, within every file system's name limit.
    text = text[:60].strip(" .")
    return f"{index:06d}-{text or 'page'}.md"


async def export_job(tools: CrawlTools, job_id: str, target: Path, form: str = "markdown") -> dict:
    """Write one Markdown file per page, or one JSONL file. Never overwrites; reads page by page."""
    if form not in ("markdown", "jsonl"):
        raise ValueError("내보내기 형식은 markdown 또는 jsonl입니다.")
    if tools.manager is None:
        raise ValueError("이 실행 환경에서는 사이트 수집 작업 기능을 사용할 수 없습니다.")
    try:
        job_id = _job_id(job_id)
    except _Problem as exc:
        raise ValueError(str(exc)) from None
    job = await tools.manager.status(job_id)
    if job is None:
        raise ValueError("작업을 찾을 수 없습니다.")
    target = Path(target)
    stream, created = None, False
    if form == "jsonl":
        if target.exists() or target.is_symlink():
            raise ValueError("출력 파일이 이미 있습니다. 기존 파일은 덮어쓰지 않습니다.")
        target.parent.mkdir(parents=True, exist_ok=True)
        stream = target.open("x", encoding="utf-8", newline="\n")
        created = True
    else:
        if target.is_symlink() or (target.exists() and (not target.is_dir() or any(target.iterdir()))):
            raise ValueError("출력 위치는 없거나 비어 있는 폴더여야 합니다.")
        target.mkdir(parents=True, exist_ok=True)
    count, after = 0, 0
    try:
        while True:
            page = await tools.manager.results(job_id, after=after, limit=50)
            for document in page.documents:
                count += 1
                title, url = _sound(_field(document, "title")), _sound(_document_url(document))
                if stream is not None:
                    line = json.dumps(dict(document), ensure_ascii=False, default=str)
                    stream.write(line.encode("utf-8", "replace").decode("utf-8") + "\n")
                    continue
                head = (f"---\ntitle: {json.dumps(title, ensure_ascii=False)}\n"
                        f"source: {json.dumps(url, ensure_ascii=False)}\n---\n\n")
                with (target / safe_name(count, title, url)).open("x", encoding="utf-8", newline="\n") as out:
                    out.write(head + _sound(_field(document, "markdown")) + "\n")
            if page.next_after is None or page.next_after <= after:
                break
            after = page.next_after
            await asyncio.sleep(0)
    except BaseException:
        if stream is not None and created:
            stream.close()
            target.unlink(missing_ok=True)
        raise
    finally:
        if stream is not None:
            stream.close()
    latest = await tools.manager.status(job_id) or job
    return {"job_id": job_id, "status": latest.status, "pages": count, "format": form,
            "output": str(target.resolve()), "partial": latest.status != "completed"}
