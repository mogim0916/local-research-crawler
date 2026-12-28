"""Public automation and the separate, local-only login entry point."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace

from ._parser_workers import ParserSlot, run_parser
from .browser import BrowserRenderer
from .login_profiles import LoginProfiles, login_site, profile_name
from .login_window import LoginWindow
from .network import SafeFetcher
from .page_interaction import (
    PageProblem, bounded, fields, identifier, options, safe_errors, seconds, url_of, view,
)
from .page_reader import ServicePageReader
from .page_session import PageSessions
from .render_egress import EgressProxy

_OPEN = ("actions", "allow_writes", "mobile", "include_frames")


@dataclass
class _Tab:
    """The public ID exists before a deferred browser has an underlying PageSessions ID."""
    key: str
    until: float
    idle: int
    created: float = field(default_factory=time.time)
    last: float = field(default_factory=time.time)
    inner: str = ""
    busy: asyncio.Task | None = field(default=None, repr=False)
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)

    def summary(self):
        return dict(session_id=self.key, expires_in=max(0, self.timer.when() - asyncio.get_running_loop().time()),
                    created_at=self.created, last_activity=self.last, pending=not self.inner)


class PublicPages:
    def __init__(self, service):
        self.service = service
        self.sessions = None
        self.tabs = {}
        self.destroyed = deque(maxlen=32)
        self.closed = False
        self.parsers = getattr(service, "_text_sem", None) or ParserSlot(2)
        self.expiring = set()

    def _arm(self, tab):
        loop = asyncio.get_running_loop()
        if tab.timer:
            tab.timer.cancel()
        when = tab.until if tab.busy else min(tab.until, loop.time() + tab.idle)

        def expire():
            task = loop.create_task(self.close(tab.key))
            self.expiring.add(task)
            task.add_done_callback(self.expiring.discard)

        tab.timer = loop.call_at(when, expire)

    def _forget(self, tab):
        tab.timer.cancel()
        self.tabs.pop(tab.key, None)
        self.destroyed.append(dict(tab.summary(), expires_in=0))

    def active(self):
        alive = {row["session_id"] for row in self.sessions.list()} if self.sessions else set()
        for tab in list(self.tabs.values()):
            if not tab.busy and tab.inner and tab.inner not in alive:
                self._forget(tab)
        return [tab.summary() for tab in self.tabs.values() if not tab.busy or tab.inner]

    def create(self, ttl=600, idle=120):
        if self.closed:
            raise PageProblem("페이지 관리자가 종료되었습니다.")
        if type(ttl) is not int or not 30 <= ttl <= 600 or type(idle) is not int or not 10 <= idle <= 120:
            raise PageProblem("ttl은 30~600초, activityTtl은 10~120초의 정수로 지정해 주세요.")
        self.active()
        if len(self.tabs) >= 3:
            raise PageProblem("페이지 세션은 동시에 3개까지 열 수 있습니다.")
        browser = self.service.browser
        if hasattr(browser, "require_enabled"):
            browser.require_enabled()
        if self.sessions is None:
            self.sessions = PageSessions(browser)
        tab = _Tab(secrets.token_urlsafe(18), asyncio.get_running_loop().time() + ttl, idle)
        self.tabs[tab.key] = tab
        self._arm(tab)
        return tab.key

    async def close(self, key):
        tab = self.tabs.get(identifier(key))
        if not tab:
            return False
        self._forget(tab)
        if tab.busy and tab.busy is not asyncio.current_task():
            tab.busy.cancel()
            await asyncio.gather(tab.busy, return_exceptions=True)
        if tab.inner:
            await self.sessions.close(tab.inner)
        return True

    async def capture(self, url, opts, *, key=None, timeout=60):
        """No cache, fallback or second submission, including on cancellation."""
        if self.closed:
            raise PageProblem("페이지 관리자가 종료되었습니다.")
        if opts.sign_in is not None:
            raise PageProblem("공개 페이지 작업에 로그인 상태를 사용할 수 없습니다.")
        if key is None:
            async with asyncio.timeout(timeout):
                rendered = await self.service.browser.render(url, opts)
                return await run_parser(self.parsers, view, url, rendered, size=len(rendered.html))

        self.active()
        tab = self.tabs.get(identifier(key))
        if not tab or tab.summary()["expires_in"] <= 0:
            raise PageProblem("열려 있는 페이지 세션을 찾을 수 없습니다.")
        if tab.busy:
            raise PageProblem("이 세션의 앞 작업이 끝난 뒤 요청해 주세요.")
        if bool(url) == bool(tab.inner):
            raise PageProblem("새 브라우저의 첫 명령에만 url을 지정해 주세요.")
        tab.busy = asyncio.current_task()
        self._arm(tab)
        try:
            async with asyncio.timeout(min(timeout + 5, tab.summary()["expires_in"])):
                if tab.inner:
                    answer = await self.sessions.act(tab.inner, opts.actions, allow_writes=opts.allow_writes,
                                                     seconds=timeout)
                else:
                    async with asyncio.timeout(timeout):
                        answer = await self.sessions.open(url, opts)
                    tab.inner = answer.session_id
                tab.last = time.time()
                answer = replace(answer, session_id=key,
                                 expires_in=min(answer.expires_in, tab.idle, tab.summary()["expires_in"]))
                result = await run_parser(self.parsers, view, url or answer.page.final_url, answer.page,
                                          answer=answer, size=len(answer.page.html))
            if answer.closed and key in self.tabs:
                self._forget(tab)
            return result
        except BaseException:
            if key in self.tabs:
                await self.close(key)
            raise
        finally:
            tab.busy = None
            if key in self.tabs:
                self._arm(tab)

    async def execute(self, key, params):
        identifier(key)
        fields(params, (), ("url", "seconds", *_OPEN))
        url = url_of(params["url"]) if "url" in params else None
        if not url:
            fields(params, ("actions",), ("seconds", "allow_writes"))
        timeout = seconds(params.get("seconds", 30))
        return (await self.capture(url, options(params), key=key, timeout=timeout)).result()

    async def call(self, operation, params):
        with safe_errors():
            if self.closed:
                raise PageProblem("페이지 관리자가 종료되었습니다.")
            if operation in ("read", "open"):
                fields(params, ("url",), _OPEN)
                url, opts = url_of(params["url"]), options(params)
                key = self.create() if operation == "open" else None
                return (await self.capture(url, opts, key=key)).result()
            if operation == "act":
                fields(params, ("session_id", "actions"), ("allow_writes", "seconds"))
                return await self.execute(params["session_id"], {k: v for k, v in params.items() if k != "session_id"})
            if operation == "list":
                fields(params)
                return {"sessions": self.active()}
            if operation == "close":
                fields(params, ("session_id",))
                return {"closed": await self.close(params["session_id"])}
            if operation == "compare":
                from .page_tracking import compare_url

                fields(params, ("url",), ("tag", "modes"))
                reader = getattr(self.service, "reader", None) or ServicePageReader(self.service)
                return await compare_url(self.service.settings, reader, params, self.parsers)
            raise PageProblem("지원하지 않는 공개 페이지 작업입니다.")

    async def aclose(self):
        if not self.closed:
            self.closed = True
            await asyncio.gather(*(self.close(k) for k in list(self.tabs)), *self.expiring, return_exceptions=True)
            if self.sessions:
                await self.sessions.aclose()


def pages(service) -> PublicPages:
    if not isinstance(getattr(service, "_pages", None), PublicPages):
        service._pages = PublicPages(service)
    return service._pages


def _profile(p):
    return dict(id=p.id, name=p.name, site=p.site, created_at=p.created_at, used_at=p.used_at, expires_at=p.expires_at)


class LocalPages:
    """One trusted desktop or local CLI owner. No service, model, job or archive handle."""

    def __init__(self, settings, *, profiles=None, browser=None, window=None):
        # Sign-ins belong to this PC, not to the version of the archive that is open.
        self.profiles = profiles if profiles is not None else LoginProfiles(settings.local_path("login-profiles"))
        self.owned = AsyncExitStack()
        if browser is None:
            fetcher = SafeFetcher(max_bytes=settings.max_download_bytes, contact=settings.crawler_contact,
                                  sec_contact_email=settings.sec_contact_email)
            egress = EgressProxy(resolver=getattr(fetcher, "_resolver", None))
            self.owned.push_async_callback(fetcher.aclose)
            self.owned.push_async_callback(egress.aclose)
            browser = BrowserRenderer(settings, fetcher, egress=egress, concurrency=1)
        self.browser = browser
        self.window = window or LoginWindow(self.profiles, executable_path=settings.browser_executable)
        self.owned.push_async_callback(browser.aclose)
        self.owned.push_async_callback(self.window.aclose)
        self.parsers = ParserSlot(1)
        self.closed = False

    async def _read(self, params):
        fields(params, ("url", "profile_id"), ("actions", "allow_writes"))
        key, url = identifier(params["profile_id"]), url_of(params["url"])
        opts = options(params, private=True)
        previous = await asyncio.to_thread(self.profiles.state_for, key, url)
        if not (previous.get("cookies") or previous.get("origins")):
            raise PageProblem("이 주소에 사용할 로그인 정보가 없습니다. 다시 로그인해 주세요.")
        opts = replace(opts, sign_in=deepcopy(previous))
        rendered = await self.browser.render(url, opts)
        if login_site(url_of(rendered.final_url)) != login_site(url):
            raise PageProblem("로그인한 사이트 밖으로 이동해 읽기를 중단했습니다.")
        result = (await run_parser(self.parsers, view, url, rendered, sign_in=previous,
                                   size=len(rendered.html))).result()
        if rendered.settled and not rendered.limits_hit and not result.get("warning") and all(
                item["ok"] for item in result["actions"]["outcomes"]):
            await asyncio.to_thread(self.profiles.refresh, key, rendered.sign_in, previous=previous)
        return result

    async def call(self, operation, params):
        with safe_errors():
            if self.closed:
                raise PageProblem("로그인 창 관리자가 종료되었습니다.")
            async with asyncio.timeout(90):
                if operation == "login_list":
                    fields(params)
                    profiles = await asyncio.to_thread(self.profiles.list)
                    problems = ["표시할 수 없는 로그인 프로필이 있습니다."] if self.profiles.problems else []
                    return bounded(dict(available=self.profiles.available, profiles=list(map(_profile, profiles)),
                                        problems=problems))
                if operation == "login_open":
                    fields(params, ("url", "name"))
                    key = await self.window.open(url_of(params["url"]), profile_name(params["name"]))
                    return {"attempt_id": identifier(key)}
                if operation in ("login_status", "login_finish", "login_cancel"):
                    fields(params, ("attempt_id",))
                    key = identifier(params["attempt_id"])
                    if operation == "login_status":
                        status = self.window.status(key)
                        result = {k: status[k] for k in ("state", "site", "profile_id")}
                        result["detail"] = {"failed": "로그인 창을 확인할 수 없습니다.",
                                            "timed_out": "로그인 제한 시간이 지났습니다."}.get(status["state"], "")
                        return bounded(result)
                    if operation == "login_finish":
                        return bounded({"profile": _profile(await self.window.finish(key))})
                    was_open = self.window.status(key)["state"] == "open"
                    await self.window.cancel(key)
                    return {"cancelled": was_open}
                if operation == "login_delete":
                    fields(params, ("profile_id",))
                    return {"deleted": await asyncio.to_thread(self.profiles.delete, identifier(params["profile_id"]))}
                if operation == "login_read":
                    return await self._read(params)
                raise PageProblem("지원하지 않는 로그인 작업입니다.")

    async def aclose(self):
        self.closed = True
        with safe_errors():
            await self.owned.aclose()
