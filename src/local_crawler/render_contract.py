"""Shared types between the parts of the page reader. No I/O and no browser imports here.

    decide_render()          render_decision.py   does this static capture need a browser?
    EgressProxy              render_egress.py     every browser connection, pinned to a checked address
    PlaywrightDriver/...     browser.py           runs the page and captures DOM, frames, screenshot
    flatten_rendered_html()  render_flatten.py    one plain HTML document for the normal extractor

The parts meet only through these types, so each can be tested with a fake of the others.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

from .page_actions import MAX_ACTIONS, MAX_SELECTOR_CHARS, MAX_WAIT_MS, Action

__all__ = ["CapturedFrame", "Egress", "EgressSession", "FRAME_ATTRIBUTE", "FlattenedHtml",
           "RenderDecision", "RenderOptions", "Screenshot"]

# Before serialising, the browser marks each captured <iframe>/<frame> element with this
# attribute; its value is the decimal CapturedFrame.index. Open shadow roots are serialised as
# declarative <template shadowrootmode="open"> children of their host element.
FRAME_ATTRIBUTE = "data-lrc-frame"


@dataclass(frozen=True)
class RenderOptions:
    """What a caller may ask of one render. Defaults suit ordinary reading."""
    wait_for_selector: str | None = None   # CSS; absence at the deadline is reported, not an error
    wait_ms: int = 0                       # extra fixed wait after the page settles
    scroll: bool = True                    # bounded scrolling so lazy content loads
    include_frames: bool = True            # capture public, robots-allowed iframes
    screenshot: Literal["viewport", "full"] | None = None
    mobile: bool = False
    actions: tuple[Action, ...] = ()
    allow_writes: bool = False
    sign_in: Mapping | None = field(default=None, repr=False)

    def __post_init__(self):
        if type(self.wait_ms) is not int or not 0 <= self.wait_ms <= MAX_WAIT_MS:
            raise ValueError(f"wait_ms must be an integer from 0 to {MAX_WAIT_MS}.")
        if self.wait_for_selector is not None and (
                not isinstance(self.wait_for_selector, str)
                or not 1 <= len(self.wait_for_selector.strip()) <= MAX_SELECTOR_CHARS):
            raise ValueError(f"wait_for_selector must contain 1..{MAX_SELECTOR_CHARS} characters.")
        if self.screenshot not in {None, "viewport", "full"}:
            raise ValueError("screenshot must be viewport or full.")
        if any(type(value) is not bool for value in (self.scroll, self.include_frames, self.mobile)):
            raise ValueError("scroll, include_frames and mobile must be booleans.")
        if type(self.allow_writes) is not bool:
            raise ValueError("allow_writes에는 참 또는 거짓을 지정해 주세요.")
        if (not isinstance(self.actions, tuple) or len(self.actions) > MAX_ACTIONS
                or not all(isinstance(action, Action) for action in self.actions)):
            raise ValueError("actions에는 해석한 작업 목록을 지정해 주세요.")
        if self.sign_in is not None and not isinstance(self.sign_in, Mapping):
            raise ValueError("로그인 프로필의 저장 상태가 올바르지 않습니다.")


@dataclass(frozen=True)
class CapturedFrame:
    """One child document. Nested frames carry their parent's index."""
    index: int
    url: str = field(repr=False)
    html: str = field(repr=False)
    parent: int | None = None   # None: the frame element is in the main document


@dataclass(frozen=True)
class Screenshot:
    png: bytes = field(repr=False)
    width: int
    height: int
    full_page: bool
    truncated: bool = False     # the page was taller than the capture limit
    format: str = "png"


@dataclass(frozen=True)
class RenderDecision:
    render: bool
    reasons: tuple[str, ...] = ()        # stable snake_case codes, also when render is False
    strong: bool = False                 # True: the static text is evidently not the page's content


@dataclass(frozen=True)
class FlattenedHtml:
    html: str
    frames_inlined: int = 0
    shadow_roots: int = 0
    removed: Mapping[str, int] = field(default_factory=dict)   # e.g. {"cookie_banner": 1}


class EgressSession(Protocol):
    """Proxy access for exactly one render; credentials stop working after aclose()."""
    server: str          # "http://127.0.0.1:<port>"
    username: str
    password: str

    @property
    def bytes_received(self) -> int: ...

    @property
    def refused(self) -> Mapping[str, int]: ...     # reason code -> count

    async def aclose(self) -> None: ...


class Egress(Protocol):
    async def open_session(self, *, max_total_bytes: int) -> EgressSession: ...

    async def aclose(self) -> None: ...
