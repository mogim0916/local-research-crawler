"""Write a tree as Markdown in one walk. Every element is written where it stands.

The whitespace, blank-line and escaping rules are those of markdownify, so that text written by the site adapters
stays the same. The walk keeps its own stack, takes lxml or BeautifulSoup trees, and accepts ready-made Markdown
for any element (`atoms`): code, formulas and tables that the caller has written itself.
"""

from __future__ import annotations

import re
from html import escape
from unicodedata import category

from lxml import etree

from .html_dom import _DISCLOSURE_ATTRIBUTE, _DISCLOSURE_END, _DISCLOSURE_START, _HEADING_TAG, _RECOVERY_ANCHOR, _TEX

_NEWLINE_SPACE = re.compile(r"(?<![\t \r\n])[\t \r\n]*[\r\n][\t \r\n]*")
_SPACES = re.compile(r"[\t ]+")
_ALL_SPACE = re.compile(r"[\t \r\n]+")
_EDGE_NEWLINES = re.compile(r"^(\n*)((?:.*[^\n])?)(\n*)$", re.DOTALL)
_LINES = re.compile(r"^(.*)", re.MULTILINE)
_BACKTICKS = re.compile(r"`+")
_NUMBERED = re.compile(r"h(\d+)")
_BLOCK = frozenset("p blockquote article div section ol ul li dl dt dd table thead tbody tfoot tr td th".split())
_LITERAL_LINK_LABEL = re.compile(r"(?<!\\)(\\*)\[([^\[\]\r\n]*)\](?=\()")
_HTML_LITERAL_PUNCTUATION = re.compile(r'[\\<>&`\[\]|~]')
_HTML_LITERAL_BLOCK = re.compile(r"(?m)^( {0,3})(#{1,6}(?=\s|$)|[+=-](?=\s|$)|[=-]+(?=\s*$)|\d{1,9}[.)](?=\s|$))")
_URI_UNSAFE = re.compile(r"[^\x21-\x7e]")
# Inline elements that the page still shows apart from their neighbours.
_APART_STYLE = re.compile(r"(?:^|;)\s*display\s*:\s*(?:block|flex|grid|table|list-item)\b", re.I)
_APART_CLASSES = frozenset(("badge", "block", "d-block"))
_INLINE_NAMES = frozenset("a abbr b cite em i mark small span strong time u".split())
_MAX_PREFIX_DEPTH = 100       # deeper quotes and lists are written without another indent: prefixes stay linear


def name_of(node) -> str:
    return node.tag if isinstance(node, etree._Element) else node.name


def _removes_inside(name) -> bool:
    return name is not None and (name in _BLOCK or _NUMBERED.match(name) is not None)


def _removes_outside(name) -> bool:
    return name == "pre" or _removes_inside(name)


def _classes_of(node) -> list[str]:
    value = node.get("class") or ""
    return value.split() if isinstance(value, str) else value


def _drops(node) -> bool:
    """Scripts other than formulas and frames are never part of the text."""
    return node.tag == "iframe" or (node.tag == "script" and not (node.get("type") or "").lower().startswith("math/tex"))


def _items(node) -> list:
    """Child strings and elements in order; text around anything left out is joined."""
    if not isinstance(node, etree._Element):
        return [child for child in node.contents
                if type(child).__name__ not in {"Comment", "Doctype"}]
    found = [node.text] if node.text else []
    for child in node:
        if isinstance(child.tag, str) and not _drops(child):
            found.append(child)
            if child.tail:
                found.append(child.tail)
        elif child.tail:
            if found and isinstance(found[-1], str):
                found[-1] += child.tail
            else:
                found.append(child.tail)
    return found


def _chomp(text):
    return (" " if text[:1] == " " else ""), (" " if text[-1:] == " " else ""), text.strip()


def _join(strings, preformatted: bool) -> str:
    """Join child results, keeping at most one blank line at each boundary."""
    if preformatted:
        return "".join(strings)
    joined = [""]
    for string in strings:
        if string[:1] != "\n" and string[-1:] != "\n":
            joined.extend(("", string, ""))
            continue
        leading, content, trailing = _EDGE_NEWLINES.match(string).groups()
        if joined[-1] and leading:
            leading = "\n" * min(2, max(len(joined.pop()), len(leading)))
        joined.extend((leading, content, trailing))
    return "".join(joined)


class _Frame:
    __slots__ = ("node", "name", "tags", "items", "index", "out", "rows")

    def __init__(self, node, name, tags):
        self.node, self.name, self.tags = node, name, tags
        self.items = _items(node)
        self.index, self.out, self.rows = 0, [], 0    # rows: `li` children written so far


class MarkdownWriter:
    """One writer for all pages; `style` selects the few inline rules in which the sources differ."""

    def __init__(self, *, style: str = "source", atoms=None, document_url: str = "", clause_anchors: bool = False,
                 autolinks: bool = True, inline_images=(), semantic_inline_html: bool = False,
                 transcript_inline_boundaries: bool = False, escape_literal_link_labels: bool = False,
                 federal_register_prose: bool = False, protect_tex: bool = False, escape_underscores: bool = True):
        self.authored, self.springer = style == "authored", style == "springer"
        self.atoms = {} if atoms is None else atoms
        self.document_url, self.clause_anchors, self.autolinks = document_url, clause_anchors, autolinks
        self.inline_images = frozenset(inline_images)
        self.semantic_inline_html = semantic_inline_html
        self.transcript_inline_boundaries = transcript_inline_boundaries
        self.escape_literal_link_labels = escape_literal_link_labels
        self.federal_register_prose = federal_register_prose
        self.protect_tex, self.escape_underscores = protect_tex, escape_underscores
        self.math_count = 0
        self.stack: list[_Frame] = []

    # -- the walk ----------------------------------------------------------------

    def convert(self, node) -> str:
        return self.write(node).strip("\n")

    def write(self, node, parent_tags=frozenset(), *, children_only: bool = False) -> str:
        """Markdown for `node`; `children_only` leaves out the element's own marks."""
        if self._written(node):
            return self.atoms[node]
        outer, self.stack = self.stack, []
        try:
            self._push(node, parent_tags)
            while True:
                frame = self.stack[-1]
                if frame.index < len(frame.items):
                    self._step(frame)
                    continue
                preformatted = "pre" in frame.tags     # its own content, or inside one
                text = _join(frame.out, preformatted)
                self.stack.pop()
                if not self.stack and children_only:
                    return text
                text = self._finish(frame, text)
                if not self.stack:
                    return text
                if text:
                    self.stack[-1].out.append(text)
        finally:
            self.stack = outer

    def _written(self, node) -> bool:
        # A BeautifulSoup element hashes its whole markup: ask only when there is anything to find.
        return bool(self.atoms) and node in self.atoms

    def _push(self, node, parent_tags):
        name = name_of(node)
        tags = parent_tags | {name}
        if _NUMBERED.match(name) or (name in {"td", "th"} and not self.authored):
            tags |= {"_inline"}
        if name in {"pre", "code", "kbd", "samp"}:
            tags |= {"_noformat"}
        self.stack.append(_Frame(node, name, tags))

    def _sibling(self, frame, index):
        """The name a neighbour is known by, for the whitespace rules: None if there is none."""
        if not 0 <= index < len(frame.items):
            return None
        item = frame.items[index]
        if isinstance(item, str):
            return ""
        return "span" if self._written(item) else name_of(item)

    def _step(self, frame):
        index = frame.index
        frame.index += 1
        item = frame.items[index]
        if isinstance(item, str):
            before, after = self._sibling(frame, index - 1), self._sibling(frame, index + 1)
            inside = _removes_inside(frame.name)
            if not item.strip():
                if inside and (before is None or after is None):
                    return
                if _removes_outside(before) or _removes_outside(after):
                    return
            text = self._text(str(item), frame)
            if _removes_outside(before) or (inside and before is None):
                text = text.lstrip(" \t\r\n")
            if _removes_outside(after) or (inside and after is None):
                text = text.rstrip()
            if text:
                frame.out.append(text)
        elif self._written(item):
            if value := self.atoms[item]:
                frame.out.append(value)
        else:
            self._push(item, frame.tags)

    def _text(self, text, frame) -> str:
        def normalized(part):
            return part if "pre" in frame.tags else _SPACES.sub(" ", _NEWLINE_SPACE.sub("\n", part))

        if "_noformat" in frame.tags:
            return normalized(text)
        if not (self.protect_tex and ("$" in text or "\\" in text)):
            return self.escape(normalized(text), frame.tags)
        # Formulas are source text: no whitespace change and no escaping.
        parts, at = [], 0
        for match in [*_TEX.finditer(text), None]:
            if part := normalized(text[at:match.start() if match else len(text)]):
                # "x" keeps the rules for line starts away from a piece that follows a formula.
                parts.append(self.escape("x" + part, frame.tags)[1:] if at else self.escape(part, frame.tags))
            if match:
                parts.append(match[0])
                self.math_count += 1
                at = match.end()
        return "".join(parts)

    def escape(self, text, parent_tags=frozenset()) -> str:
        """Escape source text only. Links and formatting are written separately."""
        if not text:
            return ""
        if self.authored:
            text = _HTML_LITERAL_PUNCTUATION.sub(r"\\\g<0>", text)
            text = _HTML_LITERAL_BLOCK.sub(lambda match: match[1] + re.sub(
                r"[^0-9]", lambda char: "\\" + char[0], match[2], count=1), text)
        if self.escape_literal_link_labels:
            text = _LITERAL_LINK_LABEL.sub(
                lambda match: match[1] * 2 + r"\[" + match[2].replace("\\", "\\\\") + r"\]", text)
        if self.federal_register_prose and "`" in text:
            text = re.sub(r"(\\*)`", lambda match: match[1] * 2 + r"\`", text)
        text = text.replace("*", r"\*")
        return text.replace("_", r"\_") if self.escape_underscores else text

    def _finish(self, frame, text) -> str:
        name = frame.name
        parent_tags = self.stack[-1].tags if self.stack else frozenset()
        method = getattr(self, "convert_" + re.sub(r"[\[\]:-]", "_", name), None)
        if method is not None:
            text = method(frame.node, text, parent_tags)
        elif (level := _NUMBERED.match(name)) is not None:
            text = self._heading(int(level[1]), frame.node, text, parent_tags)
        if (self.authored and name in _INLINE_NAMES and "_noformat" not in parent_tags and text.strip()
                and (_APART_STYLE.search(frame.node.get("style") or "")
                     or _APART_CLASSES.intersection(_classes_of(frame.node)))):
            text = " " + text.strip() + " "
        return text

    # -- blocks ------------------------------------------------------------------

    def convert_div(self, el, text, parent_tags):
        if "_inline" in parent_tags:
            return " " + text.strip() + " "
        text = text.strip()
        return "\n\n%s\n\n" % text if text else ""

    convert_article = convert_section = convert_dl = convert_div

    def _authored_block(self, el, text, parent_tags):
        return self.convert_div(el, text, parent_tags) if self.authored else text

    convert_header = convert_figure = convert_summary = _authored_block

    def convert_figcaption(self, el, text, parent_tags):
        return self.convert_div(el, text, parent_tags) if self.authored else "\n\n" + text.strip() + "\n\n"

    def convert_details(self, el, text, parent_tags):
        if not self.authored:
            return text
        block = self.convert_div(el, text, parent_tags)
        if el.get(_DISCLOSURE_ATTRIBUTE) == "collapsed_by_default" and block.strip():
            return f"\n\n{_DISCLOSURE_START}\n\n{block.strip()}\n\n{_DISCLOSURE_END}\n\n"
        return block

    def convert_p(self, el, text, parent_tags):
        if (self.federal_register_prose and self.stack
                and "footnote" in _classes_of(self.stack[-1].node)):
            # A lone footnote number before a newline must not become an empty list.
            text = re.sub(r"^\s*([0-9]+)\.\s+", lambda match: match[1] + r"\. ", text, count=1)
        if "_inline" in parent_tags:
            return " " + text.strip(" \t\r\n") + " "
        text = text.strip(" \t\r\n")
        return "\n\n%s\n\n" % text if text else ""

    def _heading(self, level, el, text, parent_tags):
        result = text
        if "_inline" not in parent_tags:
            line = _ALL_SPACE.sub(" ", text.strip())
            result = "\n\n%s %s\n\n" % ("#" * max(1, min(6, level)), line) if line else ""
        identifier = el.get("id") or ""
        if self.clause_anchors and result and _RECOVERY_ANCHOR.fullmatch(identifier):
            result += f'<a id="{identifier}"></a>\n\n'
        return result

    def convert_blockquote(self, el, text, parent_tags):
        text = text.strip(" \t\r\n")
        if "_inline" in parent_tags:
            return " " + text + " "
        if not text:
            return "\n"
        if len(self.stack) <= _MAX_PREFIX_DEPTH:
            text = _LINES.sub(lambda match: "> " + match[1] if match[1] else ">", text)
        return "\n" + text + "\n\n"

    def convert_br(self, el, text, parent_tags):
        if "_inline" in parent_tags:
            return text + " " if text else " "
        return "  \n" + text

    def convert_hr(self, el, text, parent_tags):
        return "\n\n---\n\n"

    def convert_list(self, el, text, parent_tags):
        if "li" in parent_tags:
            return "\n" + text.rstrip()
        following = False
        if self.stack:
            frame = self.stack[-1]
            for index in range(frame.index, len(frame.items)):
                item = frame.items[index]
                if isinstance(item, str) and not item.strip():
                    continue
                following = self._sibling(frame, index) not in {"ul", "ol"}
                break
        return "\n\n" + text + ("\n" if following else "")

    convert_ul = convert_ol = convert_list

    def convert_li(self, el, text, parent_tags):
        frame = self.stack[-1] if self.stack else None
        before = 0
        if frame:
            before, frame.rows = frame.rows, frame.rows + 1
        text = text.strip()
        if not text:
            return "\n"
        if frame and frame.name == "ol":
            start = str(frame.node.get("start") or "")
            bullet = "%d. " % ((int(start) if start.isdecimal() and len(start) < 10 else 1) + before)
        else:
            bullet = "- "
        if len(self.stack) <= _MAX_PREFIX_DEPTH:
            indent = " " * len(bullet)
            text = bullet + _LINES.sub(lambda match: indent + match[1] if match[1] else "", text)[len(bullet):]
        else:
            text = bullet + text
        return "%s\n" % text

    def convert_dt(self, el, text, parent_tags):
        text = _ALL_SPACE.sub(" ", text.strip())
        if "_inline" in parent_tags:
            return " " + text + " "
        return "\n\n%s\n" % text if text else "\n"

    def convert_dd(self, el, text, parent_tags):
        text = text.strip()
        if "_inline" in parent_tags:
            return " " + text + " "
        if not text:
            return "\n"
        if self.authored:
            # CommonMark has no definition lists: a marker would be invented text and an indent would mean code.
            return "%s\n" % text
        text = _LINES.sub(lambda match: "    " + match[1] if match[1] else "", text)
        return ":%s\n" % text[1:]

    def convert_pre(self, el, text, parent_tags):
        text = re.sub(r"^[ \n]*\n", "", text).rstrip(" \n")
        return "\n\n```\n%s\n```\n\n" % text if text else ""

    # -- tables that the caller did not write itself -------------------------------

    def convert_table(self, el, text, parent_tags):
        return "\n\n" + text.strip() + "\n\n"

    def convert_caption(self, el, text, parent_tags):
        return text.strip() + "\n\n"

    def convert_td(self, el, text, parent_tags):
        if self.authored:       # nested tables only: their cells read as lines
            return self.convert_div(el, text, parent_tags)
        span = el.get("colspan") or ""
        width = max(1, min(1000, int(span))) if span.isdecimal() else 1
        return " " + text.strip().replace("\n", " ") + " |" * width

    convert_th = convert_td

    def convert_tr(self, el, text, parent_tags):
        if self.authored:
            return self.convert_div(el, text, parent_tags)
        frame = self.stack[-1] if self.stack else None
        parent = frame.name if frame else ""
        cells, width = [], 0
        pending = [item for item in _items(el) if not isinstance(item, str)]
        while pending:
            node = pending.pop()
            if name_of(node) in {"td", "th"} and node not in self.atoms:
                cells.append(node)
                span = node.get("colspan") or ""
                width += max(1, min(1000, int(span))) if span.isdecimal() else 1
            if node not in self.atoms:
                pending.extend(item for item in _items(node) if not isinstance(item, str))
        first = frame is None or not any(not isinstance(item, str) for item in frame.items[:frame.index - 1])
        headrow = all(name_of(cell) == "th" for cell in cells)
        if not headrow and parent == "thead":
            headrow = sum(self._sibling(frame, i) == "tr" for i in range(len(frame.items))) == 1
        above = self.stack[-2] if len(self.stack) > 1 else None
        missing = first and (parent != "tbody" or above is None or not any(
            not isinstance(item, str) and name_of(item) == "thead" for item in above.items))
        overline = underline = ""
        if headrow and first:
            underline = "| " + " | ".join(["---"] * width) + " |\n"
        elif missing or (first and (parent == "table" or (parent == "tbody" and (above is None or not any(
                not isinstance(item, str) for item in above.items[:above.index - 1]))))):
            overline = ("| " + " | ".join([""] * width) + " |\n"
                        + "| " + " | ".join(["---"] * width) + " |\n")
        return overline + "|" + text + "\n" + underline

    # -- inline ------------------------------------------------------------------

    def _wrap(self, mark, el, text, parent_tags):
        if "_noformat" in parent_tags:
            return text
        prefix, suffix, text = _chomp(text)
        return f"{prefix}{mark}{text}{mark}{suffix}" if text else ""

    def _ambiguous_emphasis(self, el, piece):
        """Whether punctuation next to adjacent words would stop the Markdown emphasis from opening or closing."""
        frame = self.stack[-1] if self.stack else None
        around = frame.index - 1 if frame else 0
        before = frame.items[around - 1] if frame and around else None
        after = frame.items[around + 1] if frame and around + 1 < len(frame.items) else None
        source = "".join(el.itertext() if isinstance(el, etree._Element) else el.strings).strip()
        if not source:
            return False

        def punctuation(char):
            return category(char).startswith(("P", "S"))

        def word(char):
            return not char.isspace() and not punctuation(char)

        return (
            not piece[0].isspace() and isinstance(before, str) and bool(before)
            and punctuation(source[0]) and word(before[-1])
        ) or (
            not piece[-1].isspace() and isinstance(after, str) and bool(after)
            and punctuation(source[-1]) and word(after[0])
        )

    def _emphasis(self, mark, tag, el, text, parent_tags):
        """Emphasis closes before an explicit line break, so no verse line or quote prefix is lost."""
        def has_break():
            return (el.find(".//br") if isinstance(el, etree._Element) else el.find("br")) is not None

        def piece(part):
            if not part.strip():
                return part          # a formatting-only space still separates words
            leading = re.match(r"^\s*", part)[0]
            trailing = re.search(r"\s*$", part)[0]
            as_html = self.semantic_inline_html or (
                self.transcript_inline_boundaries and tag in {"em", "strong"}
                and not has_break() and self._ambiguous_emphasis(el, part))
            if as_html and "_noformat" not in parent_tags:
                return f"{leading}<{tag}>{part.strip()}</{tag}>{trailing}"
            return leading + self._wrap(mark, el, part.strip(), parent_tags) + trailing

        if "\n" not in text or not has_break():
            return piece(text)
        return "  \n".join(piece(line.rstrip(" \t")) for line in text.split("\n"))

    def _strong_or_em(self, mark, tag, el, text, parent_tags):
        if self.springer:
            # Springer alternates tags without spaces; Markdown marks would merge there.
            return f"<{name_of(el)}>{text}</{name_of(el)}>" if text.strip() else text
        return self._emphasis(mark, tag, el, text, parent_tags)

    def convert_em(self, el, text, parent_tags):
        return self._strong_or_em("*", "em", el, text, parent_tags)

    convert_i = convert_em

    def convert_strong(self, el, text, parent_tags):
        return self._strong_or_em("**", "strong", el, text, parent_tags)

    convert_b = convert_strong

    def convert_del(self, el, text, parent_tags):
        return self._emphasis("~~", "del", el, text, parent_tags)

    def convert_s(self, el, text, parent_tags):
        return self._wrap("~~", el, text, parent_tags)

    def convert_sup(self, el, text, parent_tags):
        return self._wrap("", el, text, parent_tags)

    convert_sub = convert_sup

    def convert_code(self, el, text, parent_tags):
        if "_noformat" in parent_tags:
            return text
        prefix, suffix, text = _chomp(text)
        if not text:
            return ""
        longest = max(map(len, _BACKTICKS.findall(text)), default=0)
        mark = "`" * (longest + 1)
        if longest:
            text = " " + text + " "
        return f"{prefix}{mark}{text}{mark}{suffix}"

    convert_kbd = convert_samp = convert_code

    def convert_q(self, el, text, parent_tags):
        # Ordinary pages keep the HTML quotation: added quote marks could double the source's own.
        return f"<q>{text}</q>" if self.authored else '"' + text + '"'

    def convert_script(self, el, text, parent_tags):
        return ""

    convert_style = convert_script

    def _url(self, el, key):
        value = el.get(key)
        if value is None or not isinstance(el, etree._Element):
            return value
        # As HTML serializers write addresses: spaces and non-ASCII characters percent-encoded.
        return _URI_UNSAFE.sub(lambda match: "".join(f"%{byte:02X}" for byte in match[0].encode()),
                               value.lstrip(" \t\r\n"))

    def convert_a(self, el, text, parent_tags):
        href = self._url(el, "href")
        if self.authored:
            if any(_HEADING_TAG.fullmatch(tag) for tag in parent_tags):
                # A heading that links to itself is just the heading.
                target, separator, fragment = (href or "").rpartition("#")
                if separator and target == self.document_url and fragment and any(
                        frame.node.get("id") == fragment and (frame.name == "section" or _HEADING_TAG.fullmatch(frame.name))
                        for frame in self.stack):
                    return text
        if (el.get("data-local-footnote-target") or el.get("data-local-learning-target")) and el.get("id"):
            return '<a id="' + escape(el.get("id"), quote=True) + '"></a>'
        if "_noformat" in parent_tags:
            return text
        if self.authored and "\n" in text:
            if href and (card := self._headed_card(text, href)):
                return card
            # A card wrapped in one link stays one usable link.
            text = re.sub(r"[ \t]*\n\s*", " ", text)
        prefix, suffix, text = _chomp(text)
        if not text:
            return ""
        title = el.get("title")
        if self.autolinks and text.replace(r"\_", "_") == href and not title:
            return "<%s>" % href
        title_part = ' "%s"' % title.replace('"', r"\"") if title else ""
        return "%s[%s](%s%s)%s" % (prefix, text, href, title_part, suffix) if href else text

    def _headed_card(self, text, href) -> str:
        """A link cannot hold a heading: keep the card's blocks and link its first heading."""
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        for index, line in enumerate(lines):
            if heading := re.fullmatch(r"(#{1,6}) ([^\[\]]+)", line):
                lines[index] = "%s [%s](%s)" % (heading[1], heading[2], href)
                return "\n\n" + "\n\n".join(lines) + "\n\n"
        return ""

    def convert_img(self, el, text, parent_tags):
        alt = el.get("alt") or ""
        parent = self.stack[-1].name if self.stack else ""
        if "_inline" in parent_tags and parent not in self.inline_images:
            return alt
        if self.authored and not alt.strip():
            return ""     # an unnamed picture says nothing as text; the image inventory keeps it
        title = el.get("title") or ""
        title_part = ' "%s"' % title.replace('"', r"\"") if title else ""
        return "![%s](%s%s)" % (alt, self._url(el, "src") or "", title_part)

    def convert_video(self, el, text, parent_tags):
        parent = self.stack[-1].name if self.stack else ""
        if "_inline" in parent_tags and parent not in self.inline_images:
            return text
        src = self._url(el, "src") or ""
        if not src:
            for child in _items(el):
                if not isinstance(child, str) and name_of(child) == "source" and child.get("src"):
                    src = child.get("src")
                    break
        poster = el.get("poster") or ""
        if src and poster:
            return "[![%s](%s)](%s)" % (text, poster, src)
        if src:
            return "[%s](%s)" % (text, src)
        return "![%s](%s)" % (text, poster) if poster else text
