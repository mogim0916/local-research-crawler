"""Bounded page actions. Only the caller supplies the list of operations."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .browser import _GuardedPage
    from .render_contract import Screenshot


class ActionProblem(ValueError):
    """A safe error for the caller, without the value of any argument."""


_TOUCHING = frozenset({"click", "write", "press", "select", "executeJavascript"})


@dataclass(frozen=True)
class Action:
    kind: str
    selector: str = field(default="", repr=False)
    ref: str = ""
    milliseconds: int = 0
    text: str = field(default="", repr=False)
    key: str = field(default="", repr=False)
    value: str = field(default="", repr=False)
    script: str = field(default="", repr=False)
    direction: str = "down"
    format: str = ""
    full_page: bool = False
    viewport: tuple[int, int] | None = None
    clip: tuple[float, float, float, float] | None = None
    quality: int | None = None
    settle_animations: bool = True
    landscape: bool = False
    scale: float = 1


@dataclass(frozen=True)
class ActionOutcome:
    index: int
    kind: str
    ok: bool
    problem: str = ""
    detail: str = ""


@dataclass(frozen=True)
class ScrapedState:
    url: str = field(repr=False)
    html: bytes = field(repr=False)


@dataclass(frozen=True)
class JavascriptReturn:
    type: str
    value: Any = field(repr=False)


@dataclass(frozen=True)
class ActionResults:
    outcomes: tuple[ActionOutcome, ...] = ()
    screenshots: tuple[Screenshot, ...] = ()
    scrapes: tuple[ScrapedState, ...] = ()
    returns: tuple[JavascriptReturn, ...] = ()
    pdfs: tuple[bytes, ...] = field(default=(), repr=False)


_FIELDS = {
    "wait": ("milliseconds", "selector"),
    "click": ("selector", "ref"),
    "write": ("text", "selector", "ref"),
    "press": ("key",),
    "select": ("selector", "ref", "value"),
    "scroll": ("direction", "selector"),
    "screenshot": ("fullPage", "format", "quality", "selector", "clip", "viewport", "settleAnimations"),
    "scrape": (),
    "executeJavascript": ("script",),
    "pdf": ("format", "landscape", "scale"),
}
_PAPER = ("A0", "A1", "A2", "A3", "A4", "A5", "A6", "Letter", "Legal", "Tabloid", "Ledger")
MAX_ACTIONS = 50
MAX_WAIT_MS = 30_000
MAX_SELECTOR_CHARS = 500
_JSON_LIMIT = 256 * 1024


def parse_actions(raw: object) -> tuple[Action, ...]:
    if not isinstance(raw, (tuple, list)) or len(raw) > MAX_ACTIONS:
        raise ActionProblem(f"actions에는 작업 목록을 {MAX_ACTIONS}개까지 지정해 주세요.")
    return tuple(_parse(item, f"actions[{i}]") for i, item in enumerate(raw))


def _parse(item: object, where: str) -> Action:
    def check(valid, key: str, why: str = "값이 올바르지 않습니다.") -> None:
        if not valid:
            raise ActionProblem(f"{where}.{key} {why}")

    if not isinstance(item, Mapping):
        raise ActionProblem(f"{where}에 작업 객체를 지정해 주세요.")
    kind = item.get("type")
    check(isinstance(kind, str) and kind in _FIELDS, "type", "지원하지 않는 작업입니다.")
    allowed = _FIELDS[kind]
    if len(item) > len(allowed) + 1 or any(k != "type" and k not in allowed for k in item):
        raise ActionProblem(f"{where}에 지원하지 않는 항목이 있습니다.")
    for key in allowed:
        if key not in item:
            continue
        val = item[key]
        if key in ("landscape", "fullPage", "settleAnimations"):
            check(type(val) is bool, key)
        elif key in ("quality", "milliseconds"):
            low, high = (1, 100) if key == "quality" else (0, MAX_WAIT_MS)
            check(type(val) is int and low <= val <= high, key, f"{low}~{high} 사이의 정수를 지정해 주세요.")
        elif key == "scale":
            check(type(val) in (int, float) and 0.1 <= val <= 2, key)
        elif key in ("viewport", "clip"):
            keys = ("width", "height") if key == "viewport" else ("x", "y", "width", "height")
            check(isinstance(val, Mapping) and len(val) == len(keys), key)
            for name in keys:
                n = val.get(name)
                check(type(n) in (int, float) and 0 <= n <= 100_000
                      and (key == "clip" or type(n) is int)
                      and (name in ("x", "y") or n >= 1), f"{key}.{name}")
        else:
            limit = {"selector": MAX_SELECTOR_CHARS, "script": 65_536, "text": 16_384, "value": 4096}.get(key, 100)
            check(isinstance(val, str) and len(val) <= limit
                  and (key == "value" or bool(val if key == "text" else val.strip()))
                  and not re.search(r"[\ud800-\udfff]", val), key)
    for key in ("text", "key", "value", "script", "direction"):
        if key in allowed:
            check(key in item, key, "값이 필요합니다.")
    if kind == "wait":
        check(("selector" in item) != ("milliseconds" in item), "milliseconds",
              "또는 selector 중 하나를 지정해 주세요.")
    if kind in ("click", "select", "write"):
        check(int("selector" in item) + int("ref" in item) in ((0, 1) if kind == "write" else (1,)),
              "selector", "또는 ref 중 하나를 지정해 주세요.")
    if "ref" in item:
        check(re.fullmatch(r"e[0-9]{1,18}", item["ref"]), "ref")
    if kind == "scroll":
        check(item["direction"] in ("up", "down"), "direction")
    if kind == "screenshot":
        check(item.get("format", "png") in ("png", "jpeg", "webp"), "format")
        check(sum((item.get("fullPage", False), "selector" in item, "clip" in item)) <= 1,
              "selector", "영역은 fullPage, selector, clip 중 하나만 지정해 주세요.")
    if kind == "pdf":
        check(item.get("format", "Letter") in _PAPER, "format")
    names = {"fullPage": "full_page", "settleAnimations": "settle_animations"}
    args = {names.get(k, k): v for k, v in item.items() if k != "type"}
    if "clip" in args:
        args["clip"] = tuple(args["clip"][k] for k in ("x", "y", "width", "height"))
    if "viewport" in args:
        args["viewport"] = tuple(args["viewport"][k] for k in ("width", "height"))
    return Action(kind, **args)


_DETAILS = {
    "not_found": "요소를 찾지 못했습니다. 최신 화면의 참조나 선택자를 확인해 주세요.",
    "not_visible": "요소가 보이지 않습니다.",
    "covered": "다른 요소가 가리고 있습니다.",
    "disabled": "비활성화되었거나 입력할 수 없는 요소입니다.",
    "refused_field": "파일·비밀번호·일회용 코드·카드 정보는 입력하지 않습니다. 로그인 프로필을 사용해 주세요.",
    "refused_method": "전송을 차단했습니다. 같은 사이트에 쓰려면 allow_writes=True로 명시해 주세요.",
    "refused_navigation": "주소, robots.txt 또는 다운로드 정책에 따라 이동을 차단했습니다.",
    "challenge": "사람인지 확인하는 화면입니다. 확인 절차를 풀거나 우회하지 않습니다.",
    "script_error": "스크립트를 실행하거나 결과를 JSON으로 읽을 수 없습니다.",
    "timeout": "작업 시간이 초과되었습니다.",
    "limit": "작업이 크기 또는 요청 한도에 도달했습니다.",
}


class _Failure(Exception):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail or _DETAILS[code]


SENSITIVE_FIELD_JS = r"""node => node.type === "password" || node.type === "file" ||
    /(?:^|\s)(?:(?:(?:current|new)-)?password|one-time-code|cc-\S+)(?:\s|$)/i
        .test(node.getAttribute?.("autocomplete")||"")"""


# Keep the field check and text insertion in one turn. A focus handler can replace the
# input or turn it into a password field. Never send keystrokes to the replacement.
_INSPECT = r"""(el, {op, text}) => {
    const secret = """ + SENSITIVE_FIELD_JS + r""";
    const parent = n => n.parentElement || n.getRootNode().host;
    const active = n => n.getRootNode().activeElement === n;
    const field = ["write","insert","select","press"].includes(op);
    if (!el.isConnected) return "not_found";
    if (el.matches("input[type=file]") || el.closest("label")?.control?.type === "file") return "file";
    if (field && (secret(el) || (el.form && secret(el.form)))) return "refused_field";
    if (op === "press" && el.matches("body,html") && !el.isContentEditable) return "";
    if (op === "write" && !el.isContentEditable && !el.matches("input,textarea")) return "disabled";
    if (el.matches(":disabled") || (field && el.readOnly)) return "disabled";
    for (let n=el; n; n=parent(n)) {
        if (n.inert || n.getAttribute("aria-disabled") === "true") return "disabled";
        if (/captcha|turnstile|challenge-form|human[-_]?verify|bot[-_]?check|geetest|arkose/i
            .test([n.id, n.className, n.name, n.getAttribute("aria-label")].join(" "))) return "challenge";
        if (getComputedStyle(n).opacity === "0" || getComputedStyle(n).visibility === "hidden") return "not_visible";
    }
    el.scrollIntoView({block:"nearest",inline:"nearest",behavior:"instant"});
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) return "not_visible";
    const x = (Math.max(0,box.left)+Math.min(innerWidth,box.right))/2;
    const y = (Math.max(0,box.top)+Math.min(innerHeight,box.bottom))/2;
    for (let node=el; node; node=node.getRootNode().host) {
        const hit = node.getRootNode().elementFromPoint(x,y);
        if (!hit) return "not_visible";
        if (!node.contains(hit)) return "covered:" + hit.localName + (hit.id ? "#"+hit.id.slice(0,60) :
            hit.classList.length ? "."+hit.classList[0].slice(0,60) : "");
    }
    if (op === "insert") {
        if (!active(el)) return "not_found";
        if (!el.isContentEditable && !el.matches("input,textarea") || el.readOnly) return "disabled";
        if (!document.execCommand("insertText",false,text)) return "disabled";
    }
    return "";
}"""

_FOCUS = """() => {
    let el=document.activeElement;
    while (el && el.shadowRoot && el.shadowRoot.activeElement) el=el.shadowRoot.activeElement;
    return el;
}"""


async def dispose_handles(handles):
    if handles:
        with suppress(Exception):
            await asyncio.wait_for(asyncio.gather(*(h.dispose() for h in handles), return_exceptions=True), 1)


@asynccontextmanager
async def temporary_handles():
    handles = []
    try:
        yield handles
    finally:
        await dispose_handles(handles)


async def _readable(tab, frame):
    if not tab.options.include_frames or frame in tab.tainted_frames or frame.is_detached():
        return False
    if not await frame.evaluate("() => {try {return !!top.document} catch {return false}}"):
        return False
    return frame.url in ("about:blank", "about:srcdoc") or not await tab.gate.check_navigation_target(
        frame.url, is_main=False, is_subframe=True)


async def action_frames(tab: _GuardedPage):
    """Only address the top document and readable, checked same-origin descendants."""
    yield tab.page.main_frame
    for frame in tab.page.frames[1:1 + tab.limits.max_frames]:
        with suppress(Exception):
            if await _readable(tab, frame):
                yield frame


async def _inspect(handle, op, text=None):
    result = await handle.evaluate(_INSPECT, {"op": op, "text": text})
    if result:
        if result == "file":
            raise _Failure("refused_field", "파일 선택 창을 열거나 파일을 첨부하지 않습니다.")
        if result.startswith("covered:"):
            raise _Failure("covered", _DETAILS["covered"] + " " + result[8:88])
        raise _Failure(result if result in _DETAILS else "not_found")


async def _find(tab, action, refs, handles):
    if action.ref:
        entry = refs.get(action.ref)
        if entry:
            frame, nodes, index = entry
            async for candidate in action_frames(tab):
                if candidate is frame:
                    item = await nodes.get_property(str(index))
                    handles.append(item)
                    return frame, item.as_element()
        raise _Failure("not_found")
    if action.selector:
        async for frame in action_frames(tab):
            handle = await frame.query_selector("css=" + action.selector)
            if handle:
                handles.append(handle)
                return frame, handle
        raise _Failure("not_found")

    # An inactive iframe can remember an input. Follow only the actual focus chain.
    frame = tab.page.main_frame
    for _ in range(tab.limits.max_frame_depth + 1):
        item = await frame.evaluate_handle(_FOCUS)
        handles.append(item)
        handle = item.as_element()
        if not handle:
            break
        if not await handle.evaluate("el => el.matches('iframe,frame')"):
            return frame, handle
        frame = await handle.content_frame()
        if not frame or not await _readable(tab, frame):
            break
    raise _Failure("refused_field")


@asynccontextmanager
async def _element(tab, action, refs):
    end = time.monotonic() + 5
    retried = False
    while True:
        if tab.checked_generation != tab.history_changes:
            if problem := await tab.check(checkpoint=True):
                raise _Failure(problem)
        async with temporary_handles() as handles:
            try:
                frame, handle = await _find(tab, action, refs, handles)
                if not handle:
                    raise _Failure("not_found")
                if retried or tab.checked_generation != tab.history_changes:
                    if problem := await tab.check(checkpoint=True):
                        raise _Failure(problem)
                parent = frame
                while parent.parent_frame:
                    owner = await parent.frame_element()
                    handles.append(owner)
                    await _inspect(owner, "frame")
                    parent = parent.parent_frame
                if frame is not tab.page.main_frame and (problem := await tab.challenge(frame)):
                    raise _Failure(problem)
                await _inspect(handle, action.kind)
            except _Failure as exc:
                if exc.code not in ("not_found", "not_visible", "disabled", "covered"):
                    raise
                if action.ref and exc.code == "not_found":
                    raise
                error = exc
            except Exception:
                error = _Failure("not_found")
            else:
                yield handle
                return
        if time.monotonic() >= end or not (action.selector or action.ref) or tab.refused:
            raise error
        retried = True
        await asyncio.sleep(0.08)


async def _interact(tab, action, refs):
    kind = action.kind
    if kind == "wait" and not action.selector:
        await asyncio.sleep(action.milliseconds / 1000)
        return
    if kind == "scroll" and not action.selector:
        await tab.page.evaluate("d => window.scrollBy({top:d*innerHeight,behavior:'instant'})",
                                1 if action.direction == "down" else -1)
        return
    async with _element(tab, action, refs) as handle:
        if kind == "press":
            if len(action.key) == 1:
                tab.typed.add(action.key)
            await tab.page.keyboard.press(action.key)
        elif kind == "click":
            await handle.click(timeout=5000, no_wait_after=True)
        elif kind == "write":
            await handle.focus()
            await _inspect(handle, "write")
            tab.typed.add(action.text)
            await _inspect(handle, "insert", action.text)
        elif kind == "select":
            index = await handle.evaluate("""(el,v) => {
                const choices = Array.from(el.options || []);
                const item = choices.find(o=>o.value===v) || choices.find(o=>o.label===v);
                return item ? item.matches(':disabled') ? -2 : item.index : -1;
            }""", action.value)
            if index < 0:
                raise _Failure("disabled" if index == -2 else "not_found")
            if action.value:
                tab.typed.add(action.value)
            await handle.select_option(index=index, timeout=5000)
        elif kind == "scroll":
            await handle.evaluate("(el,d) => el.scrollBy({top:el.clientHeight*d,behavior:'instant'})",
                                  1 if action.direction == "down" else -1)


# Serialize inside Chromium. Neither arbitrary objects nor uncapped return values cross the pipe.
_SCRIPT = r"""async source => {
    const AsyncFunction = (async () => {}).constructor;
    let fn;
    try { fn = new AsyncFunction("return (\n"+source.replace(/;\s*$/, "")+"\n)"); }
    catch { fn = new AsyncFunction(source); }
    const v = await fn();
    const json = JSON.stringify(v) ?? "null";
    if (json.length > 262144 || new TextEncoder().encode(json).length > 262144) return null;
    return [typeof v, json];
}"""


async def _javascript(tab: _GuardedPage, script: str) -> JavascriptReturn:
    if tab.options.sign_in is not None:
        raise _Failure("script_error", "로그인 프로필을 사용하는 페이지에서는 스크립트를 실행하지 않습니다.")
    try:
        async with asyncio.timeout(5):
            result = await tab.page.evaluate(_SCRIPT, script)
        if result is None or len(result[1].encode()) > _JSON_LIMIT:
            raise _Failure("limit")
        return JavascriptReturn(result[0], json.loads(result[1]))
    except (TimeoutError, asyncio.CancelledError):
        tab.abandoned = True
        with suppress(Exception):
            await asyncio.wait_for(tab.cdp.send("Runtime.terminateExecution"), 0.4)
        raise
    except _Failure:
        raise
    except Exception:
        raise _Failure("script_error") from None


async def _screenshot(tab, action, refs):
    old = tab.page.viewport_size
    try:
        if action.viewport:
            width, height = action.viewport
            if height > tab.limits.max_screenshot_height or width * height > tab.limits.max_screenshot_pixels:
                raise _Failure("limit")
            await tab.page.set_viewport_size({"width": width, "height": height})
        async with _element(tab, action, refs) if action.selector else nullcontext() as handle:
            shot = await tab.driver._capture_screenshot(
                tab.page, tab.gate, tab.limits, "full" if action.full_page else "viewport", time.monotonic() + 5,
                action=action, handle=handle, cdp=tab.cdp)
        if shot is None:
            raise _Failure("limit")
        return shot
    finally:
        if action.viewport and old and tab.page.viewport_size != old:
            await asyncio.wait_for(tab.page.set_viewport_size(old), 1)


async def _execute(tab, action, refs):
    if tab.private and action.kind in ("screenshot", "pdf"):
        raise _Failure("refused_field", "로그인 정보가 노출될 수 있어 이미지나 PDF로 저장하지 않습니다.")
    if action.kind == "executeJavascript":
        return await _javascript(tab, action.script)
    if action.kind == "screenshot":
        return await _screenshot(tab, action, refs)
    if action.kind == "scrape":
        return await tab.scrape()
    if action.kind == "pdf":
        pdf = await tab.page.pdf(format=action.format or "Letter", landscape=action.landscape, scale=action.scale)
        if len(pdf) > tab.limits.max_screenshot_bytes:
            raise _Failure("limit")
        return pdf
    await _interact(tab, action, refs)


async def run_actions(tab: _GuardedPage, actions: Sequence[Action], *, refs: Mapping,
                      allow_writes: bool, seconds: float) -> ActionResults:
    outcomes, shots, scrapes, returns, pdfs = [], [], [], [], []
    remaining = tab.limits.max_total_bytes
    deadline = time.monotonic() + seconds
    for index, action in enumerate(actions):
        problem = detail = ""
        tab.dialogs.clear()
        try:
            async with asyncio.timeout_at(deadline):
                problem = await tab.check(checkpoint=True)
                if not problem:
                    tab.gate.allow_writes = allow_writes
                    tab.gate.touched |= action.kind in _TOUCHING
                    value = await _execute(tab, action, refs)
                    await tab.settle(after_action=True)
                    problem = await tab.check()
                    if not problem and value is not None:
                        if isinstance(value, JavascriptReturn):
                            destination, size = returns, len(json.dumps(value.value, ensure_ascii=False).encode())
                        elif isinstance(value, ScrapedState):
                            destination, size = scrapes, len(value.html)
                        elif isinstance(value, bytes):
                            destination, size = pdfs, len(value)
                        else:
                            destination, size = shots, len(value.png)
                        remaining -= size
                        if remaining < 0:
                            raise _Failure("limit")
                        destination.append(value)
        except _Failure as exc:
            problem, detail = exc.code, exc.detail
        except TimeoutError:
            problem = "timeout"
        except Exception as exc:
            problem = "timeout" if type(exc).__name__ == "TimeoutError" else "not_found"
        finally:
            tab.gate.allow_writes = False
        if tab.refused:
            problem, detail = tab.refused, ""
        detail = " ".join(filter(None, [detail or _DETAILS.get(problem, ""), *tab.dialogs]))
        outcomes.append(ActionOutcome(index, action.kind, not problem, problem, tab.redact(detail)))
        if problem:
            break
    return ActionResults(tuple(outcomes), tuple(shots), tuple(scrapes), tuple(returns), tuple(pdfs))
