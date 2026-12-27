"""Put a parsed page into the state its visitor gets, before anything judges what is visible.

Pages often arrive with their text switched off: streamed parts wait in a hidden box for a script to move them, an
answer waits for its button, a fade-in waits for the scroll, a column waits for a wide screen. The marks that a page
lifts for every visitor are removed here, once, so that every later rule can take the remaining marks at their word.

No script runs. Only markup with one possible outcome is followed, and what no visible control opens stays hidden.
"""

from __future__ import annotations

import re
from html import escape
from html.entities import html5, name2codepoint

from lxml import etree, html

from .html_dom import MOTION_MARKS, OPENED, SPEAKS, _drop, _prose_size
from .html_nesting import standard_nesting
from .html_styles import hidden_elements
from .html_tree import parse_decoded_html
from .page_facts import declares_free_page

_HIDDEN_CLASSES = frozenset(("hidden", "is-hidden", "d-none", "display-none", "display_none"))
_HIDDEN_STYLE = re.compile(r"(?:^|(?<=;))\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)"
                           r"|content-visibility\s*:\s*hidden)\s*(?:!\s*important\s*)?(?:;|$)", re.I)
_FADED_STYLE = re.compile(r"(?:^|(?<=;))\s*opacity\s*:\s*0(?:\.0+)?\s*(?:!\s*important\s*)?(?:;|$)", re.I)
_CLOSED = frozenset(("closed", "collapsed", "hidden", "inactive"))


def parse_page(decoded: str, *, xhtml: bool = False) -> html.HtmlElement | None:
    """The tree of one decoded page as its visitor gets it, or None for empty or invalid input.

    `xhtml` is for a page served as XML, where every element ends exactly where it says."""
    if not isinstance(decoded, str):
        return None
    streamed = _STREAM_CALL.search(decoded) is not None
    root = parse_decoded_html(_spell_out(decoded if xhtml else standard_nesting(decoded)), comments=streamed)
    if root is None:
        return None
    if streamed:
        _place_streamed_parts(root)
        etree.strip_elements(root, etree.Comment, with_tail=False)
    if "shadowrootmode" in decoded:
        _open_shadow_roots(root)
    _drop_player_fallbacks(root)
    # HTML parsers normalize attribute case. No marker from the document is authoritative.
    etree.strip_attributes(root, OPENED, SPEAKS)
    if "isAccessibleForFree" in decoded:
        _trust_free_access(root)
    _show_frame(root)
    _apply_screen_width(root)
    if "opacity" in decoded:
        _finish_entrances(root)
    opening = _open_panels(root) if "aria-" in decoded or "data-state" in decoded else set()
    _mark_speaking_buttons(root, opening)
    return root


# ---- What every browser reads differently from the HTML 4 parser ----

_NAME = re.compile(r"&([A-Za-z][A-Za-z0-9]{1,31});")
_CODE = re.compile(r"(<(?:script|style)\b.*?</(?:script|style)\s*>)", re.I | re.S)


def _spell_out(decoded: str) -> str:
    """Replace the character names that HTML 5 added, such as &lbrace;. The parser would leave them as text."""
    def later(name):
        return name not in name2codepoint and name != "apos" and name + ";" in html5

    if not any(later(name) for name in set(_NAME.findall(decoded))):
        return decoded
    parts = _CODE.split(decoded)
    parts[::2] = [_NAME.sub(lambda found: escape(html5[found[1] + ";"]) if later(found[1]) else found[0], part)
                  for part in parts[::2]]
    return "".join(parts)


def _drop_player_fallbacks(root) -> None:
    """Text inside <video>, <audio> and <canvas> is for browsers that do not know them. No visitor reads it."""
    for player in root.iter("video", "audio", "canvas"):
        files = list(player.iter("source", "track"))     # the parser nests them: it does not know that they are empty
        for node in (player, *files):
            node.text = None
            for child in list(node):
                node.remove(child)
        for node in files:
            node.tail = None
            player.append(node)


# ---- Parts that arrive late ----

# React streams a late part as <div hidden id="S:1"> and then calls $RC("B:0","S:1") to put it in place of the
# fallback between <!--$?--><template id="B:0"> and <!--/$-->, or $RS("S:2","P:2") to fill <template id="P:2">.
_STREAM_CALL = re.compile(r"""\$R([CRS])\(\s*["']([^"'\s]{1,80})["']\s*,\s*["']([^"'\s]{1,80})["']""")
_MAX_STREAM_CALLS = 5000


def _place_streamed_parts(root) -> None:
    calls = [call for script in root.iter("script") for call in _STREAM_CALL.findall(script.text or "")]
    named = {node.get("id"): node for node in root.xpath("//*[contains(@id,':')]")}
    for kind, first, second in calls[:_MAX_STREAM_CALLS]:
        place, part = (second, first) if kind == "S" else (first, second)
        place, part = named.get(place), named.get(part)
        if (place is None or part is None or place.getparent() is None or part.getparent() is None
                or any(parent is part for parent in (place, *place.iterancestors()))):
            continue
        spot = place if kind == "S" else _clear_fallback(place)
        _move_inside(part, spot)
        _drop(part)
        if spot.getparent() is not None and spot.tag == "template":
            _drop(spot)


def _clear_fallback(place):
    """Remove what stood in for the late part. Returns the mark that ends the place, or `place` without one."""
    depth, passed = 0, []
    for node in place.itersiblings():
        if node.tag is etree.Comment:
            mark = (node.text or "").strip()
            if mark == "/$":
                if not depth:
                    for old in passed:
                        old.tail = None
                        old.getparent().remove(old)
                    place.tail = None
                    _drop(place)
                    return node
                depth -= 1
            elif mark in {"$", "$?", "$!", "$~"}:
                depth += 1
        passed.append(node)
    return place


def _move_inside(part, spot) -> None:
    """Move everything inside `part` to just before `spot`."""
    if part.text:
        before = spot.getprevious()
        if before is not None:
            before.tail = (before.tail or "") + part.text
        else:
            spot.getparent().text = (spot.getparent().text or "") + part.text
        part.text = None
    for child in list(part):
        spot.addprevious(child)


def _open_shadow_roots(root) -> None:
    """A declared shadow root is what the visitor sees of its host; the host's own children fill its slots."""
    for shadow in root.xpath("//template[@shadowrootmode]"):
        host = shadow.getparent()
        if host is None:
            continue
        for style in list(shadow.iter("style")):
            _drop(style)        # it applies inside this root only
        slots = {}
        for slot in shadow.iter("slot"):
            slots.setdefault(slot.get("name", ""), slot)
        filled = set()
        for child in [node for node in host if node is not shadow and isinstance(node.tag, str)]:
            slot = slots.get(child.get("slot", ""))
            if slot is None:
                child.set("hidden", "")
                continue
            if slot not in filled:
                filled.add(slot)
                slot.text = None
                for default in list(slot):
                    slot.remove(default)
            slot.append(child)
        shadow.tag = "div"


# ---- Marks that a page lifts for everyone ----

def _hidden_by_itself(node) -> bool:
    style = node.get("style")
    return ("hidden" in node.attrib or node.get("aria-hidden", "").strip().lower() == "true"
            or node.get("data-state", "").strip().lower() in _CLOSED
            or not _HIDDEN_CLASSES.isdisjoint(node.get("class", "").split())
            or bool(style and (_HIDDEN_STYLE.search(style) or _FADED_STYLE.search(style))))


def _uncover(node) -> None:
    for name in ("hidden", "inert", "aria-hidden", "data-state", "data-toggle-state"):
        node.attrib.pop(name, None)
    classes = node.get("class", "").split()
    if not _HIDDEN_CLASSES.isdisjoint(classes):
        node.set("class", " ".join(name for name in classes if name not in _HIDDEN_CLASSES))
    if style := node.get("style"):
        node.set("style", _FADED_STYLE.sub("", _HIDDEN_STYLE.sub("", style)))


def _show_frame(root) -> None:
    """A page hidden as a whole is one that has not finished loading: every visitor sees it a moment later."""
    for node in (root, root.find("body")):
        if node is not None and node.attrib and node.tag in {"html", "body"} and _hidden_by_itself(node):
            _uncover(node)


_PAYWALL_CLASSES = frozenset(("paywall", "paywall-content", "subscriber-only", "subscription-only", "restricted"))


def _hold_most_text(root, marked) -> bool:
    apart = {node for top in root.iter("head", "script", "style", "template", "noscript", "nav", "aside", "footer")
             for node in top.iter()}
    inside, size = {node for top in marked for node in top.iter()}, [0, 0]
    for node in root.iter("*"):
        for text, owner in ((node.text, node), (node.tail, node.getparent())):
            if text and owner is not None and owner not in apart:
                size[owner in inside] += len(text.strip())
    return size[True] > size[False]


def _trust_free_access(root) -> None:
    """Where the publisher declares the whole page free, the class 'paywall' is only a leftover, and so is any such mark
    around the article or most of its text. Another mark on a lesser part stays: that part can be for subscribers."""
    marked = [node for node in root.xpath("//*[@data-paywall or @class]")
              if "data-paywall" in node.attrib or not _PAYWALL_CLASSES.isdisjoint(node.get("class").lower().split())]
    if not marked:
        return
    around = set(marked) if _hold_most_text(root, marked) else {
        node for part in root.xpath("//h1 | //script[contains(., 'isAccessibleForFree')]") for node in part.iterancestors()}
    before, old = hidden_elements(root), {node: dict(node.attrib) for node in marked}
    for node in marked:
        whole = node in around or node.tag in {"html", "body", "main", "article"}
        if whole:
            node.attrib.pop("data-paywall", None)
        if classes := node.get("class"):
            node.set("class", " ".join(name for name in classes.split() if name.lower() not in (
                _PAYWALL_CLASSES if whole else {"paywall"})))
    # Removing a class can also disable selectors on other elements. Preserve the whole visibility set.
    if not declares_free_page(root, before) or (
            next(root.iter("style"), None) is not None and hidden_elements(root) != before):
        for node, attributes in old.items():
            node.attrib.clear()
            node.attrib.update(attributes)


# The display that Tailwind and Bootstrap utilities give in a window 1280 px wide, by the steps it has reached.
_STEPS = {"": 0, "sm": 1, "md": 2, "tablet": 2, "lg": 3, "laptop": 3, "desktop": 3, "xl": 4}
_SHOWN = r"block|inline(?:-block|-flex|-grid|-table)?|flex|grid|table(?:-[a-z]+)*|contents|flow-root|list-item"
_DISPLAY = re.compile(rf"(?:(sm|md|lg|xl|tablet|laptop|desktop):)?!?(?:tw-)?(?:(hidden)|{_SHOWN})!?"
                      rf"|d(?:-(sm|md|lg|xl))?-(?:(none)|{_SHOWN})")


def _apply_screen_width(root) -> None:
    for node in root.xpath("//*[contains(@class,':') and (contains(@class,'hidden') or contains(@class,'none'))]"
                           "|//*[contains(@class,'d-') and contains(@class,'-none')]"):
        classes = node.get("class").split()
        reached, hidden, responsive = -1, False, False
        for name in classes:
            if match := _DISPLAY.fullmatch(name):
                step = _STEPS[match[1] or match[3] or ""]
                responsive = responsive or step > 0
                off = bool(match[2] or match[4])
                if step > reached or (step == reached and off):
                    reached, hidden = step, off
        if not responsive:
            continue
        if hidden:
            node.set("hidden", "")
        else:
            node.set("class", " ".join(name for name in classes if name not in _HIDDEN_CLASSES))


_MOTION = re.compile(r"(?:^|;)\s*(?:-webkit-)?(?:transform|translate|scale|rotate|transition|animation|will-change)"
                     r"[\w-]*\s*:", re.I)
_OVERLAY = re.compile(r"(?:^|;)\s*(?:position\s*:\s*(?:absolute|fixed)|pointer-events\s*:\s*none)", re.I)
_BLUR_STYLE = re.compile(r"(?:^|(?<=;))\s*(?:-webkit-)?filter\s*:\s*blur\([^)]*\)\s*(?:;|$)", re.I)


def _finish_entrances(root) -> None:
    """A part that starts transparent and is set to move fades in as the visitor reaches it."""
    for node in root.xpath("//*[contains(@style,'opacity')]"):
        style = node.get("style")
        if (_FADED_STYLE.search(style) and not _OVERLAY.search(style)
                and (_MOTION.search(style) or any(name in node.attrib for name in MOTION_MARKS))):
            node.set("style", _BLUR_STYLE.sub("", _FADED_STYLE.sub("", style)))


# ---- Parts that a visible control opens ----

_CONTROL_TAGS = frozenset(("a", "button", "summary"))
_POPUP_ROLES = frozenset(("dialog", "alertdialog", "menu", "menubar", "listbox", "tooltip", "tree", "navigation"))
_FRAME_TAGS = frozenset(("nav", "footer", "aside", "dialog", "form"))
_HEADING_TAGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6", "dt"))
_ITEM_TAGS = frozenset(("div", "section", "article", "li", "dl", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6"))


def _role(node) -> str:
    return node.get("role", "").strip().lower()


def _open_panels(root) -> set:
    """Show what a tab or an accordion button opens, and return those controls. Menus and popups stay closed."""
    named, controls, opening = {}, [], set()
    for node in root.xpath("//*[@id or @aria-controls or @aria-expanded or @data-state or @role='tab']|//button"):
        if "id" in node.attrib:
            named.setdefault(node.get("id"), node)
        if (node.tag in _CONTROL_TAGS or _role(node) in {"button", "tab"}
                or "aria-controls" in node.attrib and "hidden" not in node.attrib):
            controls.append(node)
    labelled = {}
    for panel in root.xpath("//*[@aria-labelledby][@hidden or @aria-hidden or @data-state or @style or @class]"):
        for name in panel.get("aria-labelledby").split():
            labelled.setdefault(name, []).append(panel)
    seen_tab = False
    for control in controls:
        # Its state tells about what it opens. The control itself, and the box around it, are on the page.
        if control.get("data-state", "").strip().lower() in _CLOSED:
            del control.attrib["data-state"]
            for box in control.iterancestors():
                if (box.tag not in _ITEM_TAGS or _role(box) in _POPUP_ROLES
                        or box.get("data-state", "").strip().lower() not in _CLOSED):
                    break
                del box.attrib["data-state"]
        if control.get("aria-haspopup", "false").strip().lower() != "false" or not _offered(control):
            continue
        seen_tab = seen_tab or _role(control) == "tab"
        panels = [named.get(name) for name in control.get("aria-controls", "").split()]
        for owner in (control, control.getparent()):    # an accordion may name the heading around its button
            panels.extend(labelled.get(owner.get("id"), ()) if owner is not None else ())
        if not panels and "aria-expanded" in control.attrib:
            box = control.getparent()
            owner = box if box is not None and box.tag in _HEADING_TAGS and control.getnext() is None else control
            panels.append(next(owner.itersiblings("*"), None))
        for panel in panels:
            if panel is not None and _is_panel(panel):
                _open(panel)
                if _prose_size(panel):
                    opening.add(control)
    if seen_tab:
        for panel in root.xpath("//*[@role='tabpanel']"):
            _open(panel)
    return opening


_ACCORDION = re.compile(r"accordion|collaps|expand|toggle|faq|question|spoiler", re.I)
_BUTTON_WORDS = re.compile(
    r"(?:(?:read|show|view|see|load|learn)\s+)?(?:more|less|all)(?:\s+\w+)?|(?:expand|collapse|open|close)(?:\s+all)?|toggle\b.*|menu"
    r"|(?:더|모두|전체|자세히|상세)\s*(?:보기|읽기|펼치기|접기)|더보기|펼치기|펼쳐\s*보기|접기|열기|닫기|자세히|메뉴"
    r"|もっと(?:見る|読む)|すべて(?:見る|表示)|閉じる|開く|展开|收起|查看更多|更多", re.I)


def _mark_speaking_buttons(root, opening: set) -> None:
    """The question above an answer and a card that can be clicked are buttons on many pages. Their words are text."""
    for button in list(root.iter("button")):
        words = " ".join(button.text_content().split())
        if (len(words) < 2 or button.get("type", "").strip().lower() in {"submit", "reset"} or _role(button)
                or button.get("aria-haspopup", "false").strip().lower() != "false" or _BUTTON_WORDS.fullmatch(words)
                or not _offered(button)):
            continue
        parent = button.getparent()
        titled = parent.tag in _HEADING_TAGS
        answer = next((parent if titled else button).itersiblings("*"), None)
        title = (button in opening or titled
                 or _ACCORDION.search(button.get("class", "")) is not None and answer is not None
                 and _is_panel(answer) and _prose_size(answer) > 0)
        if title:
            button.set(SPEAKS, "title")
        elif len(words) >= 60 or button.xpath(".//h1|.//h2|.//h3|.//h4|.//h5|.//h6|.//p|.//a[@href]"):
            button.set(SPEAKS, "card")


def _open(panel) -> None:
    if _hidden_by_itself(panel):
        _uncover(panel)
    panel.set(OPENED, "")


def _offered(control) -> bool:
    """Whether a visitor can see this control, outside the site's own menus."""
    tab = _role(control) == "tab"
    for node in (control, *control.iterancestors()):
        if node.attrib and _hidden_by_itself(node):
            return False
        if not tab and (node.tag in _FRAME_TAGS or _role(node) in _POPUP_ROLES | {"banner", "contentinfo"}
                        or node.tag == "header" and next(node.iterancestors("article", "main"), None) is None):
            return False
    return True


def _is_panel(panel) -> bool:
    if panel.tag in _FRAME_TAGS or panel.tag in {"html", "body", "header"} or _role(panel) in _POPUP_ROLES:
        return False
    return _role(panel) == "tabpanel" or _prose_size(panel, links=True) <= 2 * _prose_size(panel)
