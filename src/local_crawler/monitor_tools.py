"""One lazy monitor controller per service. Only the server owner starts its scheduler."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import replace
from pathlib import Path

from .crawl_contract import PageRead, ReadProblem
from .extraction_formats import sources
from .monitor_targets import MonitorScope, monitor_options, validate_config
from .page_changes import PageCopy, invalid_page
from .page_formats import write_page
from .page_privacy import check_copy, history_page, redact_links, redact_urls
from .page_reader import ServicePageReader
from .watch_runner import MonitorReading, WatchRunner, remaining_seconds
from .watch_store import MAX_PAGES, DetailTooLarge, WatchStore, WatchStoreError

BODY_LIMIT = 65536
# The local envelope adds {"check":...} and moves the numeric next offset up one level.
_LOCAL_DETAIL_BYTES = 4 * 1024**2 - len(b'{"check":}')
_REQUIRED = {
    "list": set(), "create": {"config"}, "get": {"monitor_id"}, "update": {"monitor_id", "config"},
    "delete": {"monitor_id"}, "run": {"monitor_id"}, "checks": {"monitor_id"}, "check": {"monitor_id", "check_id"},
}
_PAGE_STATUS = ("new", "same", "changed", "removed", "error")


class MonitorProblem(ValueError):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _validate(operation, params):
    if not isinstance(operation, str) or operation not in _REQUIRED or not isinstance(params, dict):
        raise MonitorProblem("모니터 작업과 입력 형식을 확인해 주세요.")
    required = _REQUIRED[operation]
    optional = {"limit", "offset"} if operation in ("list", "checks", "check") else set()
    if operation == "check":
        optional.add("status")
    if required - params.keys() or params.keys() - required - optional:
        raise MonitorProblem("모니터 작업에 필요한 항목이 빠졌거나 지원하지 않는 항목이 있습니다.")
    for key in required - {"config"}:
        if not isinstance(params[key], str) or not re.fullmatch("[0-9a-f]{32}", params[key]):
            raise MonitorProblem("모니터 또는 확인 기록의 식별자를 확인해 주세요.")
    if "config" in params and (not isinstance(params["config"], dict) or not params["config"]):
        raise MonitorProblem("저장할 모니터 설정을 입력해 주세요.")
    if "status" in params and params["status"] not in _PAGE_STATUS:
        raise MonitorProblem("페이지 상태는 new, same, changed, removed 또는 error입니다.")
    limit, offset = params.get("limit", 50), params.get("offset", 0)
    if type(limit) is not int or not 1 <= limit <= MAX_PAGES or type(offset) is not int or not 0 <= offset <= 2**31 - 1:
        raise MonitorProblem("조회 개수는 1~200, 시작 위치는 0 이상의 정수로 입력해 주세요.")
    if "config" in params:
        raw = json.dumps(params["config"], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(raw.encode()) > BODY_LIMIT:
            raise MonitorProblem("설정이 크기 한도를 넘었습니다.", 413)
    return limit, offset


def _store_path(settings):
    archive = Path(settings.db_path)
    path = settings.local_path("monitors.db")
    protected = [archive, getattr(settings, "crawl_jobs_path", None), getattr(settings, "model_usage_path", None)]
    if path.is_symlink() or any(p and (Path(p).resolve() == path.resolve()
                                       or (path.exists() and Path(p).exists() and path.samefile(p))) for p in protected):
        raise MonitorProblem("보관함·작업 파일과 모니터 전용 파일은 서로 다른 경로여야 합니다.")
    return path


class MonitorController:
    def __init__(self, service, settings, reader):
        self.settings = settings
        self.reader = reader if reader is not None else ServicePageReader(service)
        self.model = getattr(service, "extraction_model", None) if getattr(settings, "llm", None) == "on" else None
        self._runner = None
        self._scheduler = self._closing = None
        self._runs = set()

    async def _read(self, target, seconds):
        loop = asyncio.get_running_loop()
        start = loop.time()
        options = monitor_options(target.get("scrapeOptions", {}))
        deadline = start + min(seconds, options.read.timeout_seconds)
        async with asyncio.timeout_at(deadline):
            reading = await self._read_page(target, options, deadline)
            # A reader may finish synchronously or swallow cancellation.
            remaining_seconds(deadline)
            return reading

    async def _read_page(self, target, options, deadline):
        url = target["url"]
        scope = target.get("_scope") or MonitorScope()
        if scope.reason(url):
            raise ReadProblem("확인 범위를 벗어났습니다.", code="out_of_scope")
        try:
            page = await self.reader.read(url, options.read, scope=scope)
        except ReadProblem as exc:
            if exc.final_url and scope.reason(exc.final_url):
                raise ReadProblem("확인 범위를 벗어났습니다.", code="out_of_scope") from None
            raise
        remaining_seconds(deadline)
        if not isinstance(page, PageRead) or page.url != url or scope.reason(page.final_url):
            raise ReadProblem("요청한 공개 페이지를 확인할 수 없습니다.", code="out_of_scope")
        directives = check_copy(page)
        links = () if "nofollow" in directives else page.links
        page = await asyncio.to_thread(history_page, page)
        copy = PageCopy(page.final_url, page.markdown, page.title)
        if invalid_page(copy):
            raise ReadProblem("공개된 본문을 확인할 수 없습니다.", code="restricted" if page.markdown.strip() else "empty")
        if options.selection.narrows and page.document is None:
            raise ReadProblem("본문 범위를 선택할 수 없습니다.", code="unsupported")
        fmt = options.extraction
        if fmt:
            raw = target.get("scrapeOptions", {})
            views = await asyncio.to_thread(sources, page, {"onlyMainContent": True} | raw, (fmt,))
            copy = replace(copy, markdown=views["json"].markdown)
            if invalid_page(copy):
                raise ReadProblem("본문을 확인할 수 없습니다.", code="empty")
            if target.get("_text_only"):
                return MonitorReading(replace(copy, markdown=redact_urls(copy.markdown)), page.status_code)
            result = await fmt.run(self.model, views["json"], seconds=remaining_seconds(deadline))
            if not isinstance(result.data, dict) or not result.evidence or result.missing:
                raise ReadProblem("추출한 값을 검증할 수 없습니다.", code="unverified")
            copy = replace(copy, data=redact_links(result.data))
            if not options.markdown:
                copy = replace(copy, markdown="", title="")
        elif options.selection.narrows:
            selected = await asyncio.to_thread(write_page, page.document, options.selection)
            copy = replace(copy, markdown=selected["markdown"])
        return MonitorReading(replace(copy, markdown=redact_urls(copy.markdown)), page.status_code, links)

    def _open(self):
        if self._closing:
            raise MonitorProblem("모니터를 종료하고 있습니다.", 503)
        if self._runner is None:
            try:
                store = WatchStore(_store_path(self.settings),
                                   validate=lambda data, changed: validate_config(data, changed, self.model))
            except (OSError, WatchStoreError):
                raise MonitorProblem("모니터 전용 저장소를 열 수 없습니다.", 503) from None
            self._runner = self._new_runner(store)
        return self._runner

    def _new_runner(self, store):
        return WatchRunner(store, self._read, model=self.model, webhook_secret=getattr(self.settings, "webhook_secret", ""))

    async def _joined_run(self, store, mid):
        # In managed mode even webhook workers must stop before the request releases its admission.
        runner = self._new_runner(store)
        try:
            return await runner.run(mid)
        finally:
            await runner.aclose()

    async def call(self, operation, params, *, detail_bytes=_LOCAL_DETAIL_BYTES, join=False):
        try:
            limit, offset = _validate(operation, params)
            runner = self._open()
            store = runner.store
            mid = params.get("monitor_id")
            if operation in ("create", "update"):
                config = params["config"]
                try:
                    monitor = store.create(config) if operation == "create" else store.update(mid, config)
                except ValueError as exc:
                    raise MonitorProblem(str(exc)) from None
                return {"monitor": monitor}
            if operation == "list":
                budget = detail_bytes + len(b'{"check":}') - len(b'{"monitors":}')
                return {"monitors": store.list(limit=limit, offset=offset, byte_limit=budget)}
            if operation == "get":
                return {"monitor": store.get(mid)}
            if operation == "delete":
                return {"deleted": store.delete(mid)}
            if operation == "checks":
                store.get(mid)
                budget = detail_bytes + len(b'{"check":}') - len(b'{"checks":}')
                return {"checks": store.checks(mid, limit=limit, offset=offset, byte_limit=budget)}
            if operation == "check":
                detail = store.check(mid, params["check_id"], limit=limit, offset=offset,
                                     status=params.get("status"), byte_limit=detail_bytes, batch_bytes=3 * 1024**2)
                next_offset = detail.pop("next", None)
                return {"check": detail, **({"next": next_offset} if next_offset is not None else {})}
            if operation != "run":
                raise MonitorProblem("지원하지 않는 모니터 작업입니다.")
            task = asyncio.create_task(self._joined_run(store, mid) if join else runner.run(mid))
            self._runs.add(task)
            try:
                return {"check": await task}
            finally:
                self._runs.discard(task)
        except MonitorProblem:
            raise
        except DetailTooLarge as exc:
            raise MonitorProblem(str(exc), 413) from None
        except KeyError:
            raise MonitorProblem("모니터 또는 확인 기록을 찾을 수 없습니다.", 404) from None
        except WatchStoreError:
            raise MonitorProblem("모니터 저장소나 실행 권한을 확인한 뒤 다시 시도해 주세요.", 503) from None
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise MonitorProblem("모니터 입력 형식과 크기를 확인해 주세요.") from None
        except Exception:
            raise MonitorProblem("모니터 작업을 완료하지 못했습니다.", 500) from None

    async def _serve(self):
        while not self._closing:
            try:
                await self._open().serve()
                return
            except MonitorProblem:
                logging.getLogger(__name__).warning("모니터 저장소를 열지 못해 잠시 뒤 다시 시도합니다.")
                await asyncio.sleep(30)

    async def start(self):
        if self._closing is None and (self._scheduler is None or self._scheduler.done()):
            self._scheduler = asyncio.create_task(self._serve())

    async def _close(self):
        work = list(self._runs)
        if self._scheduler:
            work.append(self._scheduler)
        for task in work:
            task.cancel()
        await asyncio.gather(*work, return_exceptions=True)
        if self._runner:
            try:
                await self._runner.aclose()
            finally:
                self._runner.store.close()

    @property
    def closed(self):
        return self._closing is not None and self._closing.done()

    async def aclose(self):
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await asyncio.shield(self._closing)


def monitors(service, *, settings=None, reader=None) -> MonitorController:
    controller = getattr(service, "_monitor_controller", None)
    if not isinstance(controller, MonitorController):
        controller = MonitorController(service, settings if settings is not None else service.settings, reader)
        service._monitor_controller = controller
    return controller
