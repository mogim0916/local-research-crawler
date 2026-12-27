"""Short-lived, isolated browser tabs with one serialized stream of answers each."""

from __future__ import annotations

import asyncio
import math
import secrets
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

from .browser import BrowserRenderError, BrowserRenderer, BrowserUnavailable, RenderedPage
from .network import normalize_url
from .page_actions import MAX_ACTIONS, Action, ActionProblem, action_frames, dispose_handles
from .render_contract import RenderOptions


@dataclass(frozen=True)
class Element:
    ref: str
    role: str
    name: str
    selector: str
    state: str = ""


@dataclass(frozen=True)
class SessionAnswer:
    session_id: str
    page: RenderedPage
    elements: tuple[Element, ...]
    expires_in: float
    closed: str = ""


# Keep the actual nodes in a JSHandle. Selectors are for the visitor, never for resolving a ref.
_NODES = r"""() => {
    const roles = "button,link,textbox,searchbox,checkbox,combobox,tab,menuitem,option,radio," +
                  "switch,slider,spinbutton,listbox,treeitem,menuitemradio,menuitemcheckbox";
    const selector = "a[href],area[href],button,input:not([type=hidden]),select,textarea,summary," +
        "[contenteditable=true],[contenteditable=''],[onclick],[tabindex]:not([tabindex='-1'])," +
        roles.split(",").map(r => '[role="'+r+'"]').join(",");
    const nodes = [], offscreen = [], roots = [document];
    let left=60000;
    for (const root of roots) {
        const walker = document.createTreeWalker(root,NodeFilter.SHOW_ELEMENT);
        while(left-- > 0) {
            const el = walker.nextNode();
            if (!el) break;
            if (el.shadowRoot) roots.push(el.shadowRoot);
            if (el.matches(selector) && !el.closest("[hidden],[inert],[aria-hidden=true]") &&
                el.checkVisibility({opacityProperty:true,visibilityProperty:true})) {
                const box = el.getBoundingClientRect();
                if (!box.width || !box.height) continue;
                if (box.bottom>0 && box.right>0 && box.left<innerWidth && box.top<innerHeight) nodes.push(el);
                else if (offscreen.length<200) offscreen.push(el);
                if (nodes.length >= 200) return nodes;
            }
        }
    }
    return nodes.concat(offscreen).slice(0,200);
}"""

_DESCRIBE = r"""(nodes, signed) => nodes.map((el, i) => {
    const type=el.type, tag=el.localName;
    const get=k=>el.getAttribute(k)||"";
    const inputRoles = {button:'button',reset:'button',submit:'button',image:'button',number:'spinbutton',
        radio:'radio',checkbox:'checkbox',search:'searchbox',range:'slider'};
    const role = get('role') || ({a:'link',area:'link',summary:'button',select:'combobox',textarea:'textbox',
        input:inputRoles[type]||'textbox'})[tag] || (el.isContentEditable?'textbox':'button');
    const state = [];
    if (type==='password') state.push('password');
    if (el.matches(':disabled') || get('aria-disabled')==='true') state.push('disabled');
    if (el.checked || get('aria-checked')==='true') state.push('checked');
    if (get('aria-expanded')==='true' || (tag==='summary' && el.parentElement?.open)) state.push('expanded');
    if (get('aria-selected')==='true') state.push('selected');
    if (el.readOnly) state.push('readonly');
    const text = n => n && !n.matches("textarea,input,select,[contenteditable]") ? n.innerText || "" : "";
    const labelled = get('aria-labelledby').split(/\s+/).slice(0,10)
        .map(id=>text(el.getRootNode().getElementById(id))).join(" ").trim();
    const name = labelled || get("aria-label") || text(el.labels?.[0]) || text(el) ||
                 get("alt") || get("title") || get("placeholder") ||
                 (tag === "button" || (tag === "input" && inputRoles[type] === "button") ? el.value : "");
    const parts=[];
    for(let n=el; n && parts.length<32; n=n.parentElement) {
        if(!signed && n.id && n.id.length<100) {parts.unshift("#"+CSS.escape(n.id));break;}
        let k=1;
        for(let s=n.previousElementSibling;s;s=s.previousElementSibling) if(s.localName===n.localName) k++;
        parts.unshift(CSS.escape(n.localName)+":nth-of-type("+k+")");
    }
    const r=el.getBoundingClientRect();
    return {i, role:role.length <= 60 ? role : "", name:signed && name.length > 4096 ? "" : name.slice(0,4096),
        state:state.join(" "), selector:parts.join(" > ").slice(0,500),
        visible:r.bottom>0 && r.right>0 && r.left<innerWidth && r.top<innerHeight};
})"""


@dataclass
class _Session:
    session_id: str
    deadline: float
    pending: asyncio.Future
    task: asyncio.Task = field(init=False)
    idle_at: float = math.inf
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    requests: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(1))
    refs: dict = field(default_factory=dict)
    serial: int = 0
    ready: bool = False

    def remaining(self):
        return max(0, min(self.deadline, self.idle_at) - time.monotonic())

    async def release(self):
        await dispose_handles({nodes for _, nodes, _ in self.refs.values()})
        self.refs.clear()

    async def elements(self, tab):
        await self.release()
        candidates, result = [], []
        acquired = set()
        try:
            async for frame in action_frames(tab):
                try:
                    nodes = await frame.evaluate_handle(_NODES)
                    acquired.add(nodes)
                    for row in await nodes.evaluate(_DESCRIBE, tab.private is not None):
                        candidates.append((row, frame, nodes))
                except Exception:
                    continue  # A frame can disappear between the two calls.
            clean = tab.private.clean if tab.private else str
            for row, frame, nodes in sorted(candidates, key=lambda c: not c[0]["visible"])[:200]:
                self.serial += 1
                ref = f"e{self.serial}"
                self.refs[ref] = (frame, nodes, row["i"])
                # Remove reflected state before truncating the label, including long tokens.
                name = " ".join(clean(row["name"]).split())[:120]
                result.append(Element(ref, clean(row["role"]), name,
                                      clean(row["selector"]), row["state"]))
            return tuple(result)
        finally:
            await dispose_handles(acquired - {nodes for _, nodes, _ in self.refs.values()})


class PageSessions:
    def __init__(self, renderer: BrowserRenderer, *, limit: int = 3, idle_seconds: float = 120,
                 total_seconds: float = 600):
        if type(limit) is not int or limit < 1 or not all(
                math.isfinite(n) and n > 0 for n in (idle_seconds, total_seconds)):
            raise ValueError("세션 개수와 대기 시간, 전체 시간을 확인해 주세요.")
        self.renderer = renderer
        self.limit, self.idle, self.total = limit, idle_seconds, total_seconds
        self._sessions: dict[str, _Session] = {}
        self._closed = False

    async def open(self, url: str, options: RenderOptions | None = None) -> SessionAnswer:
        self.renderer.require_enabled()
        if self._closed or self.renderer._closed:
            raise BrowserUnavailable("브라우저 세션 관리자가 닫혀 있습니다.")
        if len(self._sessions) >= self.limit:
            raise BrowserRenderError("열 수 있는 페이지 세션 수를 초과했습니다.", code="budget_exhausted")
        clean = normalize_url(url)
        opts = options or RenderOptions()
        item = _Session(secrets.token_urlsafe(18), time.monotonic() + self.total,
                        asyncio.get_running_loop().create_future())
        self._sessions[item.session_id] = item
        item.task = asyncio.create_task(self._serve(item, clean, opts))
        self.renderer._active_tasks.add(item.task)

        def finished(task):
            self.renderer._active_tasks.discard(task)
            self._sessions.pop(item.session_id, None)
            if not item.pending.done():
                item.pending.set_exception(BrowserRenderError("페이지 세션이 종료되었습니다.", code="browser_error"))

        item.task.add_done_callback(finished)
        answer = await self._answer(item)
        item.ready = not answer.closed
        return answer

    async def _answer(self, item):
        try:
            return await item.pending
        except asyncio.CancelledError:
            await self.close(item.session_id)
            raise

    async def _serve(self, item, url, opts):
        renderer = self.renderer
        try:
            async with asyncio.timeout_at(item.deadline), AsyncExitStack() as stack:
                async with renderer._sem, asyncio.timeout(renderer.limits.deadline + (
                        renderer.limits.actions_seconds if opts.actions else 0)):
                    started = time.monotonic()
                    driver, gate, proxy, session = await stack.enter_async_context(
                        renderer.visit(url, opts, renderer.fetcher.check_robots))
                    tab = await stack.enter_async_context(
                        driver.open_page(gate, gate.limits, opts, proxy=proxy, persistent=True))
                    # A tab may disappear even in the middle of a long caller-specified wait.
                    for event in (tab.inst.disconnect_event, tab.gone):
                        watcher = asyncio.create_task(event.wait())
                        watcher.add_done_callback(lambda task: not task.cancelled() and item.task.cancel())
                        stack.callback(watcher.cancel)
                    stack.push_async_callback(item.release)
                    raw = await tab.start(url)
                while True:
                    page = renderer.result(raw, gate, session, time.monotonic() - started)
                    closed = raw.settle_reason if tab.abandoned else gate.stop_reason or ""
                    async with asyncio.timeout(5):
                        elements = () if closed else await item.elements(tab)
                    item.idle_at = 0 if closed else time.monotonic() + self.idle
                    if item.pending.done():
                        return
                    item.pending.set_result(SessionAnswer(item.session_id, page, elements,
                                                          0 if closed else item.remaining(), closed))
                    if closed:
                        return
                    try:
                        actions, writes, deadline = await asyncio.wait_for(item.requests.get(), item.remaining())
                    except TimeoutError:
                        return
                    async with asyncio.timeout_at(deadline + gate.limits.grace_seconds):
                        started = time.monotonic()
                        tab.soft_deadline = started + gate.limits.grace_seconds
                        results = await tab.act(actions, item.refs, writes, max(0, deadline - started))
                        raw = await tab.capture(results)
        except (BrowserUnavailable, BrowserRenderError) as exc:
            if not item.pending.done():
                item.pending.set_exception(exc)
        except Exception as exc:
            if not item.pending.done():
                code = "timeout" if isinstance(exc, TimeoutError) else "browser_error"
                item.pending.set_exception(BrowserRenderError("페이지 세션을 계속할 수 없습니다.", code=code))

    async def act(self, session_id: str, actions: Sequence[Action], *, allow_writes: bool = False,
                  seconds: float = 30) -> SessionAnswer:
        if (type(seconds) not in (int, float) or not 0 < seconds < math.inf or type(allow_writes) is not bool
                or len(actions) > MAX_ACTIONS or not all(isinstance(a, Action) for a in actions)):
            raise ActionProblem("actions, allow_writes 또는 seconds 값이 올바르지 않습니다.")
        item = self._sessions.get(session_id)
        if not item or not item.ready:
            raise BrowserRenderError("열려 있는 페이지 세션을 찾지 못했습니다.", code="browser_error")
        deadline = min(item.deadline, time.monotonic() + min(seconds, self.total))
        steps = tuple(actions)
        # Reserve both slots before handing work to the tab. An expired waiter must never execute later.
        async with AsyncExitStack() as slots:
            try:
                async with asyncio.timeout_at(deadline):
                    await slots.enter_async_context(item.lock)
                    await slots.enter_async_context(self.renderer._sem)
                    if time.monotonic() >= deadline:
                        raise TimeoutError
            except TimeoutError:
                raise BrowserRenderError("페이지 작업 대기 시간이 초과되었습니다.", code="timeout") from None
            if not item.ready or item.task.done() or item.remaining() <= 0:
                raise BrowserRenderError("페이지 세션이 종료되었습니다.", code="browser_error")
            item.idle_at = math.inf
            item.pending = asyncio.get_running_loop().create_future()
            item.requests.put_nowait((steps, allow_writes, deadline))
            return await self._answer(item)

    def list(self) -> list[dict]:
        return [{"session_id": s.session_id, "expires_in": s.remaining()} for s in self._sessions.values()
                if s.ready and not s.task.done() and s.remaining() > 0]

    async def close(self, session_id: str) -> bool:
        item = self._sessions.get(session_id)
        if not item:
            return False
        item.ready = False
        item.task.cancel()
        await asyncio.gather(item.task, return_exceptions=True)
        return True

    async def aclose(self) -> None:
        self._closed = True
        await asyncio.gather(*(self.close(key) for key in tuple(self._sessions)))
