"""Attach the monitor wire contract to the caller's authenticated v2 router."""
from __future__ import annotations

import re
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .monitor_tools import BODY_LIMIT, MonitorProblem, monitors
from .watch_schedule import parse_schedule

_RESPONSE_LIMIT = 10 * 1024**2
_DATA = {"create": "monitor", "get": "monitor", "update": "monitor", "list": "monitors", "delete": "deleted",
         "run": "check", "checks": "checks", "check": "check"}
_CODES = {400: "BAD_REQUEST", 404: "NOT_FOUND", 413: "PAYLOAD_TOO_LARGE", 503: "SERVICE_UNAVAILABLE"}


def _paging(request, operation):
    allowed = {"limit", "skip", "status"} if operation == "check" else {"limit", "offset"}
    if operation not in ("list", "check", "checks"):
        allowed = set()
    params = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed or key in params:
            raise MonitorProblem("지원하지 않거나 중복된 조회 조건입니다.")
        if key != "status":
            if not re.fullmatch("[0-9]{1,10}", value):
                raise MonitorProblem("조회 개수와 시작 위치는 정수로 입력해 주세요.")
            value = int(value)
        params[key] = value
    if "skip" in params:
        params["offset"] = params.pop("skip")
    return params


def install_monitor_routes(router: APIRouter, *, service, reader, settings, read_json):
    controller = monitors(service, settings=settings, reader=reader)

    async def dispatch(request, operation, **params):
        try:
            paging = _paging(request, operation)
            if operation == "run" and request.headers.get("content-length") == "0":
                async for chunk in request.stream():
                    if chunk:
                        raise MonitorProblem("지금 확인할 때는 추가 설정을 받지 않습니다.")
            elif operation in ("create", "update", "run"):
                try:
                    body = await read_json(request, max_bytes=BODY_LIMIT)
                except Exception as exc:
                    # JSON parser errors can contain raw duplicate keys.
                    if getattr(exc, "status_code", None) == 413:
                        raise MonitorProblem("요청 본문이 허용 크기를 초과했습니다.", 413) from None
                    raise MonitorProblem("요청 본문을 JSON 객체로 보내 주세요.") from None
                if operation != "run":
                    if "schedule" in body:
                        try:
                            schedule = parse_schedule(body["schedule"], "UTC")
                        except ValueError as exc:
                            raise MonitorProblem(str(exc)) from None
                        body["schedule"] = {"cron": schedule.cron, "timezone": schedule.timezone}
                    params["config"] = body
                elif body:
                    raise MonitorProblem("지금 확인할 때는 추가 설정을 받지 않습니다.")
            result = await controller.call(operation, params | paging, detail_bytes=_RESPONSE_LIMIT)
            if operation == "delete" and not result["deleted"]:
                raise MonitorProblem("모니터를 찾을 수 없습니다.", 404)
            answer = {"success": True, "data": result[_DATA[operation]]}
            if "next" in result:
                # Only validated IDs and filters. The SDK resolves this against its own API address.
                query = {"limit": paging.get("limit", 50), "skip": result["next"]}
                if "status" in paging:
                    query["status"] = paging["status"]
                path = f"/v2/monitor/{params['monitor_id']}/checks/{params['check_id']}"
                answer["next"] = f"{path}?{urlencode(query)}"
            response = JSONResponse(answer, headers={"Cache-Control": "no-store"})
            if len(response.body) > _RESPONSE_LIMIT:
                raise MonitorProblem("한 번에 조회할 개수를 줄여 주세요.", 413)
            return response
        except MonitorProblem as exc:
            return JSONResponse({"success": False, "error": str(exc), "code": _CODES.get(exc.status_code, "INTERNAL_ERROR")},
                                status_code=exc.status_code, headers={"Cache-Control": "no-store"})

    @router.post("/monitor")
    async def create_monitor(request: Request):
        return await dispatch(request, "create")

    @router.get("/monitor")
    async def list_monitors(request: Request):
        return await dispatch(request, "list")

    @router.get("/monitor/{monitorId}")
    async def get_monitor(request: Request, monitorId: str):
        return await dispatch(request, "get", monitor_id=monitorId)

    @router.patch("/monitor/{monitorId}")
    async def update_monitor(request: Request, monitorId: str):
        return await dispatch(request, "update", monitor_id=monitorId)

    @router.delete("/monitor/{monitorId}")
    async def delete_monitor(request: Request, monitorId: str):
        return await dispatch(request, "delete", monitor_id=monitorId)

    @router.post("/monitor/{monitorId}/run")
    async def run_monitor(request: Request, monitorId: str):
        return await dispatch(request, "run", monitor_id=monitorId)

    @router.get("/monitor/{monitorId}/checks")
    async def list_monitor_checks(request: Request, monitorId: str):
        return await dispatch(request, "checks", monitor_id=monitorId)

    @router.get("/monitor/{monitorId}/checks/{checkId}")
    async def get_monitor_check(request: Request, monitorId: str, checkId: str):
        return await dispatch(request, "check", monitor_id=monitorId, check_id=checkId)
