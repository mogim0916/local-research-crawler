"""Close the tags of a page where the HTML standard closes them, before the parser reads it.

libxml2 closes tags by the rules of HTML 4. One <div> left open inside <nav> makes it ignore </nav>, and the rest of the
page ends up inside the menu. Browsers follow the standard's stack of open elements, and so does this module: it adds
the end tags that the standard implies and drops the ones that it ignores. The text itself is never changed.

Left out, because it only moves formatting around: rebuilding unclosed <b> or <font> in the next paragraph, and moving
stray text out of a table.
"""

from __future__ import annotations

import re

_SPACE = r"\t\n\f\r "
_ATTRIBUTES = (rf"(?:[{_SPACE}/]+|=?[^{_SPACE}/>=]+(?:[{_SPACE}]*=[{_SPACE}]*"
               rf"(?:\"[^\"]*\"|'[^']*'|[^{_SPACE}\"'>][^{_SPACE}>]*)?)?|=)*+>")
_TOKEN = re.compile(rf"<!--(?:-?>|.*?(?:--!?>|\Z))|<[!?][^>]*>|<(/?)([a-zA-Z][^{_SPACE}/>]*){_ATTRIBUTES}", re.S)


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _tag(names: str) -> re.Pattern:
    return re.compile(rf"<(/?)(?:{names})(?=[{_SPACE}/>])", re.I)


_VOID = _names("area base basefont bgsound br col embed frame hr img input keygen link meta param source track wbr")
_FRAME = _names("html head body")
_IN_HEAD = _names("base basefont bgsound link meta noframes noscript script style template title")
_HEAD_BOXES = _names("noscript template")
_HEADINGS = _names("h1 h2 h3 h4 h5 h6")
_FORMATTING = _names("a b big code em font i nobr s small strike strong tt u")
_BLOCKS = _HEADINGS | _names(
    "address article aside blockquote center dd details dialog dir div dl dt fieldset figcaption figure footer form"
    " header hgroup li listing main menu nav ol p pre search section summary ul")
_CLOSE_P = _BLOCKS | _names("hr plaintext table xmp")
_SECTIONS = _names("tbody thead tfoot")
_CELLS = _names("td th")
_TABLE_PARTS = _SECTIONS | _CELLS | _names("tr caption colgroup")
_IN_TABLE = _SECTIONS | _names("table tr")
_SCOPE = _CELLS | _names("applet caption marquee object select table template")
_SPECIAL = _BLOCKS | _SCOPE | _TABLE_PARTS | _names("button iframe noscript textarea")
_ITEM = {"li": _names("li"), "dd": _names("dd dt"), "dt": _names("dd dt")}
_ITEM_SCOPE = _SPECIAL - _names("address div p")
_LISTS = _names("ol ul")
_IMPLIED_END = _names("dd dt li optgroup option p rb rp rt rtc")
_P_SCOPE = _SCOPE | {"button"}

# What stands inside these is text up to the end tag, whatever it looks like.
_RAW_END = {name: re.compile("</" + "".join(f"[{c}{c.upper()}]" for c in name) + rf"(?=[{_SPACE}/>])")
            for name in ("iframe", "noembed", "noframes", "script", "style", "textarea", "title", "xmp")}
_DRAWING = {name: _tag(name) for name in ("svg", "math")}
# HTML that starts inside a drawing ends the drawing.
_BREAKOUT = _tag("b|big|blockquote|br|center|code|dd|div|dl|dt|em|embed|h[1-6]|hr|i|img|li|listing|menu|nobr|ol|p|pre"
                 "|ruby|s|small|span|strong|strike|sub|sup|table|tt|u|ul|var")
_HTML_INSIDE = _tag("foreignobject|desc|title")
_SLASH_IN_VALUE = re.compile(rf"=[{_SPACE}]*[^{_SPACE}\"'>][^{_SPACE}>]*/>\Z")

_MAX_STEPS = 4_000_000
# The most seen on 2,412 real pages was 292,024. A page of millions of tags is read as it stands, instead of for ten seconds.
_MAX_TAGS = 600_000


def standard_nesting(text: str) -> str:
    """The same page with every implied end tag written out. Returns `text` itself when nothing needed a change."""
    return text if text.count("<") > _MAX_TAGS else _Nesting(text).read()


class _Nesting:
    def __init__(self, text: str):
        self.text, self.edits, self.steps = text, [], 0
        self.names: list[str] = []              # the open elements, outermost first
        self.spots: list[tuple[int, int]] = []  # where each start tag stands
        self.leaving: set[int] = set()          # depths of elements that end as soon as what is inside them has ended
        self.begun = False                      # whether the body has begun

    def read(self) -> str:
        text, at = self.text, 0
        last = text.rfind(">") + 1      # a tag that never ends is no tag, and looking for its end takes long
        while found := _TOKEN.search(text, at, last):
            start, at = found.span()
            closing, name = found.groups()
            if name is None:
                continue
            name = name.lower()
            if name in _FRAME:
                self._frame(name, closing, start, at)
                continue
            if not (self.begun or closing or name in _IN_HEAD or name == "frameset"
                    or not _HEAD_BOXES.isdisjoint(self.names)):
                self.begun = True
                self.edits.append((start, start, "<body>"))
            if closing:
                self._end(name, start, at)
            elif name in _DRAWING:
                at = self._drawing(name, start, at)
            elif name in _RAW_END:
                if name == "xmp":
                    self._close(self._find("p", _P_SCOPE), start)
                end = _RAW_END[name].search(text, at)
                if end is None:
                    break
                self._open_slashed(start, at)
                at = text.find(">", end.end()) + 1 or len(text)
            else:
                self._start(name, start, at)
            if self.steps > _MAX_STEPS:
                return text
        return self._written()

    def _frame(self, name: str, closing: str, start: int, end: int) -> None:
        """The body begins once and lasts to the end of the file, wherever </body> or a second <html> may stand."""
        if self.begun or closing and name != "head":
            self.edits.append((start, end, ""))
        elif name == "body":
            self.begun = True

    def _written(self) -> str:
        if not self.edits:
            return self.text
        parts, at = [], 0
        for start, end, new in self.edits:
            parts += (self.text[at:start], new)
            at = end
        parts.append(self.text[at:])
        return "".join(parts)

    # ---- The stack ----

    def _find(self, name: str, barriers) -> int:
        """The depth of the innermost open `name` that no barrier separates from here, or -1."""
        names = self.names
        for depth in range(len(names) - 1, -1, -1):
            self.steps += 1
            if names[depth] == name:
                return depth
            if names[depth] in barriers:
                break
        return -1

    def _close(self, depth: int, at: int) -> None:
        """End every element from `depth` inwards, just before the text position `at`."""
        if depth < 0 or depth >= len(self.names):
            return
        self.edits.append((at, at, "".join(f"</{name}>" for name in reversed(self.names[depth:]))))
        self._forget(depth)

    def _forget(self, depth: int) -> None:
        del self.names[depth:], self.spots[depth:]
        if self.leaving:
            self.leaving = {place for place in self.leaving if place < depth}

    def _settle(self, at: int) -> None:
        """End the elements that were only waiting for what stood inside them."""
        while self.leaving and len(self.names) - 1 in self.leaving:
            self._close(len(self.names) - 1, at)

    # ---- Start tags ----

    def _start(self, name: str, start: int, end: int) -> None:
        names = self.names
        if name in _ITEM:
            for depth in range(len(names) - 1, -1, -1):
                self.steps += 1
                if names[depth] in _ITEM[name]:
                    self._close(depth, start)
                    break
                if names[depth] in _ITEM_SCOPE:
                    break
        if name in _CLOSE_P:
            if name == "table" and names and names[-1] in _IN_TABLE:
                self._close(self._find("table", ()), start)
            self._close(self._find("p", _P_SCOPE), start)
            if name in _HEADINGS and names and names[-1] in _HEADINGS:
                self._close(len(names) - 1, start)
        elif name in _TABLE_PARTS:
            if not self._enter_table(name, start, end):
                return
        elif name in {"option", "optgroup"}:
            if names and names[-1] == "option":
                self._close(len(names) - 1, start)
            if name == "optgroup" and names and names[-1] == "optgroup":
                self._close(len(names) - 1, start)
        elif name == "button":
            self._close(self._find("button", _SCOPE), start)
        elif name in {"a", "nobr"}:
            depth = self._find(name, _SCOPE)
            if depth >= 0 and _SPECIAL.isdisjoint(names[depth:]):
                self._end_formatting(depth, start, start)
        if name in _VOID or name not in _SPECIAL and self._slashed(start, end):
            return
        if name == "form":
            if "form" in names and self._find("form", {"template"}) >= 0:
                self.edits.append((start, end, ""))     # a form inside a form is ignored
                return
            if names and names[-1] in _IN_TABLE:
                self.edits.append((end, end, "</form>"))
                return
        self._open_slashed(start, end)
        names.append(name)
        self.spots.append((start, end))

    def _slashed(self, start: int, end: int) -> bool:
        return self.text[end - 2] == "/" and not _SLASH_IN_VALUE.search(self.text, start, end)

    def _open_slashed(self, start: int, end: int) -> None:
        """To a browser <div/> only begins an element. The parser would end it at once."""
        if self._slashed(start, end):
            self.edits.append((end - 2, end - 1, ""))

    def _enter_table(self, name: str, start: int, end: int) -> bool:
        """End the cell, row or section that this part follows. False when it stands outside every table."""
        names, table = self.names, len(self.names) - 1
        while table >= 0 and names[table] not in {"table", "template"}:
            self.steps += 1
            table -= 1
        if table < 0:
            self.edits.append((start, end, ""))
            return False
        inside = table + 1
        if name in _CELLS or name == "tr":
            if inside < len(names) and names[inside] in _SECTIONS:
                inside += 1
            if name in _CELLS and inside < len(names) and names[inside] == "tr":
                inside += 1
        self._close(inside, start)
        if name in _CELLS and names[-1] != "tr" and names[-1] != "template":
            self.edits.append((start, start, "<tr>"))
            names.append("tr")
            self.spots.append((start, start))
        return True

    def _drawing(self, name: str, start: int, end: int) -> int:
        """Pass over a drawing as one piece. Returns where reading goes on."""
        text, depth, at = self.text, 1, end
        if text[end - 2] == "/":
            return end
        while depth and (found := _DRAWING[name].search(text, at)):
            self.steps += 1
            at = text.find(">", found.end()) + 1 or len(text)
            if found[1]:
                depth -= 1
            elif text[at - 2] != "/":
                depth += 1
        if name == "math" and not depth:
            return at
        html = _BREAKOUT.search(text, end, at if not depth else len(text))
        if html is None:
            return at if not depth else len(text)
        if _HTML_INSIDE.search(text, end, html.start()):
            return at if not depth else end
        self.edits.append((html.start(), html.start(), f"</{name}>"))
        return html.start()

    # ---- End tags ----

    def _end(self, name: str, start: int, end: int) -> None:
        names = self.names
        if names and names[-1] == name:
            self._forget(len(names) - 1)
            if self.leaving:
                self._settle(end)
            return
        if name in _HEADINGS:
            depth = max(self._find(level, _SCOPE) for level in _HEADINGS)
            if depth >= 0 and names[depth] != name:
                self._close(depth, start)
                self.edits.append((start, end, ""))
                self._settle(end)
                return
        elif name in _TABLE_PARTS or name == "table":
            depth = self._find(name, {"table", "template"})
        elif name == "p":
            depth = self._find(name, _P_SCOPE)
        elif name == "li":
            depth = self._find(name, _SCOPE | _LISTS)
        elif name in _BLOCKS or name in _SCOPE or name == "button":
            depth = self._find(name, _SCOPE)
        elif name in _FORMATTING:
            depth = self._find(name, _SCOPE)
        elif name in _VOID or name in _DRAWING:
            return
        else:
            depth = self._find(name, _SPECIAL)
        if depth < 0:
            self.edits.append((start, end, ""))
        elif name in _FORMATTING or name == "form":
            if _SPECIAL.isdisjoint(names[depth + 1:]):
                self._end_formatting(depth, start, end)
            else:
                if name == "form":
                    while names[-1] in _IMPLIED_END:
                        self._close(len(names) - 1, start)
                self.leaving.add(depth)
                self.edits.append((start, end, ""))
                self._settle(end)
        else:
            self._close(depth + 1, start)
            self._forget(depth)
            self._settle(end)

    def _end_formatting(self, depth: int, start: int, end: int) -> None:
        """End one element and open again what began inside it, as in <b>one <i>two</b> three</i>."""
        inner = [(name, spot) for name, spot in zip(self.names[depth + 1:], self.spots[depth + 1:])
                 if name in _FORMATTING][:8]
        self._close(depth, start)
        self.edits.append((start, end, "".join(self.text[slice(*spot)] for _, spot in inner)))
        self._settle(end)
        for name, spot in inner:
            self.names.append(name)
            self.spots.append(spot)
