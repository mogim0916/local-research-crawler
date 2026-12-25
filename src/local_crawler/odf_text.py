"""OpenDocument text (`.odt`), and the reader of OpenDocument content that presentations use as well.

Written from OASIS OpenDocument 1.3, part 3. Styles are followed only as far as the text needs them: what is hidden,
raised or a title, and which mark a list shows. Pages, headers and footers are not laid out.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from functools import lru_cache

from ._office_text import (
    SYMBOL_FONTS, Flow, Links, Notes, finish, number_text, raised, symbol_text, web_address,
)
from .document_base import MAX_SPAN, DocumentParseError
from .xml_package import Package, bounded

MAX_CELLS = 300_000
MAX_TEXT = 20_000_000       # characters read, shown or not: a few bytes may ask for many spaces or cells
_NS = {prefix: f"urn:oasis:names:tc:opendocument:xmlns:{name}:1.0" for prefix, name in (
    ("office", "office"), ("text", "text"), ("table", "table"), ("style", "style"), ("draw", "drawing"),
    ("presentation", "presentation"), ("chart", "chart"), ("meta", "meta"), ("manifest", "manifest"),
    ("svg", "svg-compatible"), ("fo", "xsl-fo-compatible"))} | {
    "xlink": "http://www.w3.org/1999/xlink", "dc": "http://purl.org/dc/elements/1.1/",
    "math": "http://www.w3.org/1998/Math/MathML", "xml": "http://www.w3.org/XML/1998/namespace"}
_PREFIXES = {uri: prefix for prefix, uri in _NS.items()}
_SHAPES = frozenset("draw:" + name for name in (
    "frame g a custom-shape rect ellipse circle polygon polyline path regular-polygon line connector caption measure"
    " control page-thumbnail").split())
_INDEXES = frozenset("text:" + name for name in (
    "table-of-content illustration-index table-index object-index user-index alphabetical-index bibliography").split())
_WRAPPERS = frozenset(("text:section", "text:index-body", "text:index-title", "text:list-item", "text:list-header",
                       "draw:text-box", "office:text"))
_SILENT = frozenset((
    "office:forms", "office:annotation-end", "text:sequence-decls", "text:variable-decls", "text:user-field-decls",
    "text:dde-connection-decls", "text:alphabetical-index-auto-mark-file", "text:soft-page-break", "text:bookmark",
    "text:bookmark-start", "text:bookmark-end", "text:reference-mark-start", "text:reference-mark-end", "text:change",
    "text:change-start", "text:change-end", "text:ruby-text", "text:number", "svg:title", "svg:desc",
    "office:event-listeners", "table:calculation-settings", "text:script", "table:table-column", "table:table-columns",
    "table:table-header-columns", "table:table-column-group"))
_SEQUENCE_KINDS = (("가", "ganada"), ("ㄱ", "consonant"), ("①", "circled"), ("㉮", "circled_ganada"),
                   ("㉠", "circled_consonant"), ("❶", "black_circled"), ("일", "hangul"), ("一", "chinese"), ("１", "wide"))


@lru_cache(maxsize=4096)
def _short(tag: str) -> str:
    uri, _, name = tag[1:].partition("}")
    return f"{_PREFIXES.get(uri, '?')}:{name}"


def name_of(node) -> str:
    return _short(node.tag)


@lru_cache(maxsize=1024)
def q(name: str) -> str:
    prefix, _, local = name.partition(":")
    return f"{{{_NS[prefix]}}}{local}"


def whole(value: str | None, default: int = 1) -> int:
    return int(value) if value and re.fullmatch(r"[0-9]{1,9}", value) else default


def _number_kind(style, form: str) -> str:
    if form in {"a", "A"}:
        return "lower" if form == "a" else "upper"
    if form in {"i", "I"}:
        return "roman" if form == "i" else "ROMAN"
    return next((kind for first, kind in _SEQUENCE_KINDS if form.startswith(first)), "decimal")


class OdfReader:
    """Walks the content of one package; the callers choose where the text goes."""

    def __init__(self, package: Package):
        self.package = package
        manifest = package.xml("META-INF/manifest.xml")
        if manifest is not None and next(manifest.iter(q("manifest:encryption-data")), None) is not None:
            raise DocumentParseError(f"{package.engine}_encrypted: the file is protected by a password.",
                                     code="encrypted_document")
        self.root = package.xml("content.xml")
        if self.root is None or name_of(self.root) != "office:document-content":
            raise package.damaged("the package has no OpenDocument content.")
        self.links, self.notes, self.omitted = Links(), Notes(), Counter()
        self.first_heading = ""
        self.cells = self.characters = 0
        self.objects: dict[str, Flow] = {}
        self.floating: list = []                                # shapes of the paragraph being read
        self.styles: dict[tuple[str, str], object] = {}
        self.list_styles: dict[str, dict[int, object]] = {}
        self.outline: dict[int, object] = {}
        self.outline_counts: dict[int, int] = {}
        self.style_value = lru_cache(maxsize=20_000)(self._style_value)
        self.is_title = lru_cache(maxsize=5000)(self._titled)
        self.list_counts: dict[str, dict[int, int]] = {}        # by the id and by the style of a list
        self._read_styles(self.root)
        styles = package.xml("styles.xml")
        if styles is not None:
            # The automatic styles there belong to headers and footers, under names that the content uses too.
            for part in styles.findall(q("office:styles")):
                self._read_styles(part)
            for kind in ("header", "footer"):
                self.omitted[kind] += sum(any(text.strip() for text in node.itertext())
                                          for node in styles.iter(q(f"style:{kind}")))

    def _read_styles(self, part) -> None:
        for node in part.iter(q("style:style")):
            self.styles.setdefault((node.get(q("style:family"), ""), node.get(q("style:name"), "")), node)
        for node in part.iter(q("text:list-style"), q("text:outline-style")):
            levels = {whole(level.get(q("text:level"))): level for level in node}
            if name_of(node) == "text:outline-style":
                self.outline = self.outline or levels
            self.list_styles.setdefault(node.get(q("style:name"), ""), levels)

    def _style_chain(self, family: str, name: str | None):
        for _ in range(20):         # a style that is its own ancestor ends here too
            node = self.styles.get((family, name or ""))
            if node is None:
                return
            yield node
            name = node.get(q("style:parent-style-name"))

    def _style_value(self, family: str, name: str | None, attribute: str) -> str:
        """The nearest value of a formatting attribute: of the style itself or of an ancestor."""
        for node in self._style_chain(family, name):
            for properties in node:
                if (value := properties.get(q(attribute))) is not None:
                    return value
        return ""

    def _titled(self, name: str | None) -> bool:
        return any((node.get(q("style:display-name")) or node.get(q("style:name"))) == "Title"
                   for node in self._style_chain("paragraph", name))

    def _charge(self, count: int) -> None:
        self.characters += count
        if self.characters > MAX_TEXT:
            raise self.package.limit("the text is too long.")

    # -- inline ------------------------------------------------------------------

    def _inline(self, node, runs: list, url: str = "", position: int = 0, font: str = "") -> None:
        self._put(node.text, runs, url, position, font)
        for child in node:
            self._inline_child(child, runs, url, position, font)
            self._put(child.tail, runs, url, position, font)

    def _put(self, text: str | None, runs: list, url: str, position: int, font: str) -> None:
        if text:
            self._charge(len(text))
            text = re.sub(r"[ \t\r\n]+", " ", text)
            if font:
                text, unknown = symbol_text(text, font)
                self.omitted["symbol"] += unknown
            runs.append((raised(text, position), url))

    def _inline_child(self, child, runs: list, url: str, position: int, font: str) -> None:
        name = name_of(child)
        if name == "text:span":
            style = child.get(q("text:style-name"))
            if self.style_value("text", style, "text:display") == "none":
                self._hide(child)
                return
            shift = self.style_value("text", style, "style:text-position").split(" ")[0]
            if shift:
                number = re.match(r"-?[0-9]+", shift)
                position = (1 if shift == "super" else -1 if shift == "sub"
                            else (int(number[0]) > 0) - (int(number[0]) < 0) if number else 0)
            family = (self.style_value("text", style, "fo:font-family")
                      or self.style_value("text", style, "style:font-name")).strip("'\"")
            self._inline(child, runs, url, position,
                         font if not family else family if family.lower() in SYMBOL_FONTS else "")
        elif name == "text:a":
            self._inline(child, runs, web_address(child.get(q("xlink:href"))), position, font)
        elif name == "text:s":
            count = whole(child.get(q("text:c")))
            self._charge(count)
            runs.append((" " * count, url))
        elif name in {"text:tab", "text:line-break"}:
            runs.append(("\t" if name == "text:tab" else "\n", url))
        elif name == "text:note":
            body, flow = child.find(q("text:note-body")), Flow(inline=True)
            outer, self.floating = self.floating, []
            if body is not None:
                self.blocks(body, flow)
            self.floating = outer
            citation = child.find(q("text:note-citation"))
            shown = "" if citation is None else citation.get(q("text:label")) or "".join(citation.itertext())
            runs.append((self.notes.add(flow, shown), ""))
        elif name == "office:annotation":
            self.omitted["comment"] += 1
        elif name == "text:hidden-text" and child.get(q("text:is-hidden")) != "false":
            self._hide(child)
        elif name == "text:ruby":
            self._inline(child, runs, url, position, font)
            if ruby := "".join("".join(part.itertext()) for part in child.findall(q("text:ruby-text"))):
                runs.append((f"({ruby})", url))
        elif name in _SHAPES:
            self.floating.append(child)
        elif name not in _SILENT:
            self._inline(child, runs, url, position, font)      # fields show their last value

    def _hide(self, node) -> None:
        self.omitted["hidden_text"] += any(text.strip() for text in node.itertext())

    def _hidden_paragraph(self, node) -> bool:
        return (self.style_value("paragraph", node.get(q("text:style-name")), "text:display") == "none"
                or any(field.get(q("text:is-hidden")) == "true" for field in node.iter(q("text:hidden-paragraph"))))

    # -- blocks ------------------------------------------------------------------

    def paragraph(self, node, flow: Flow, item: tuple[int, str] | None = None, *, further: int = 0) -> None:
        """Write a paragraph or heading: as an `item` (level, shown mark) or as a `further` one of the item at that level."""
        if self._hidden_paragraph(node):
            self._hide(node)
            return
        outer, self.floating = self.floating, []
        runs: list[tuple[str, str]] = []
        self._inline(node, runs)
        text = self.links.join(runs)
        if name_of(node) == "text:h" or self.is_title(node.get(q("text:style-name"))):
            level = whole(node.get(q("text:outline-level"))) if name_of(node) == "text:h" else 1
            mark = item[1] if item else self._outline_mark(node, level) if name_of(node) == "text:h" else ""
            if text.strip():
                self.first_heading = self.first_heading or text
                flow.heading(level, f"{mark} {text}" if any(char.isalnum() for char in mark) else text)
        elif item and item[1]:
            flow.item(item[0], item[1], text)
        elif further:
            flow.more(further, text)
        else:
            flow.para(text)
        shapes, self.floating = self.floating, outer
        for shape in shapes:
            self.shape(shape, flow)

    def _outline_mark(self, node, level: int) -> str:
        if node.get(q("text:is-list-header")) == "true" or not any(char.strip() for char in node.itertext()):
            return ""
        return self._next_mark(self.outline, self.outline_counts, level, node)

    def _next_mark(self, levels: dict, counts: dict[int, int], level: int, item) -> str:
        """Count one item of a list or one heading, and give the mark that it shows."""
        style = levels.get(level)
        start = whole(style.get(q("text:start-value"))) if style is not None else 1
        counts[level] = whole(item.get(q("text:start-value")), counts[level] + 1 if level in counts else start)
        for deeper in [key for key in counts if key > level]:
            del counts[deeper]
        if style is None or not name_of(style).endswith(("-style-number", "outline-level-style")):
            return "-" if style is None or style.get(q("text:bullet-char")) != "" else ""
        numbers = []
        for shown in range(max(1, level - whole(style.get(q("text:display-levels"))) + 1), level + 1):
            shown_style = levels.get(shown)
            form = shown_style.get(q("style:num-format"), "") if shown_style is not None else ""
            if form:
                numbers.append(number_text(counts.get(shown, whole(shown_style.get(q("text:start-value")))),
                                           _number_kind(shown_style, form)))
        if not style.get(q("style:num-format")):
            numbers = []
        return style.get(q("style:num-prefix"), "") + ".".join(numbers) + style.get(q("style:num-suffix"), "")

    def list(self, node, flow: Flow, level: int = 1, style: str = "", counts: dict | None = None) -> None:
        style = node.get(q("text:style-name")) or style
        if counts is None:
            known = node.get(q("text:continue-list")) or (
                style if node.get(q("text:continue-numbering")) == "true" else "")
            counts = self.list_counts.get(known, {})
            for key in (node.get(q("xml:id")), style):
                if key:
                    self.list_counts[key] = counts
        levels = self.list_styles.get(style, {})
        for item in node:
            if name_of(item) not in {"text:list-item", "text:list-header"}:
                continue
            first = True
            for child in item:
                if name_of(child) == "text:list":
                    self.list(child, flow, level + 1, style, counts)
                elif name_of(child) in {"text:p", "text:h"}:
                    mark = None
                    if first and name_of(item) == "text:list-item" and any(
                            text.strip() for text in child.itertext()):
                        mark = (level, self._next_mark(levels, counts, level, item))
                    first = first and mark is None
                    self.paragraph(child, flow, mark, further=level if mark is None else 0)
                else:
                    self.block(child, flow)

    def blocks(self, parent, flow: Flow) -> None:
        for child in parent:
            self.block(child, flow)

    def block(self, node, flow: Flow) -> None:
        name = name_of(node)
        if name in {"text:p", "text:h"}:
            self.paragraph(node, flow)
        elif name == "text:list":
            flow.end_list()
            self.list(node, flow)
            flow.end_list()
        elif name == "text:numbered-paragraph":
            style = node.get(q("text:style-name"), "")
            level = whole(node.get(q("text:level")))
            counts = self.list_counts.setdefault(node.get(q("text:list-id")) or style, {})
            mark = self._next_mark(self.list_styles.get(style, {}), counts, level, node)
            for child in node:
                if name_of(child) in {"text:p", "text:h"}:
                    self.paragraph(child, flow, (level, mark))
        elif name == "table:table":
            self.table(node, flow)
        elif name == "text:section" and node.get(q("text:display")) == "none" or (
                name == "text:section" and node.get(q("text:display")) == "condition"
                and node.get(q("text:is-hidden")) == "true"):
            self._hide(node)
        elif name in _INDEXES or name in _WRAPPERS:
            self.blocks(node, flow)
        elif name == "text:tracked-changes":
            self.omitted["deleted_text"] += sum(1 for _ in node.iter(q("text:deletion")))
        elif name in _SHAPES:
            self.shape(node, flow)
        elif name == "office:annotation":
            self.omitted["comment"] += 1
        elif name not in _SILENT and not name.endswith("-source") and any(text.strip() for text in node.itertext()):
            self.omitted[name.partition(":")[2][:40]] += 1

    # -- tables ------------------------------------------------------------------

    def _rows(self, table):
        """(row, belongs to the header) in order, out of all groups."""
        for child in table:
            name = name_of(child)
            if name == "table:table-row":
                yield child, False
            elif name == "table:table-header-rows":
                yield from ((row, True) for row, _ in self._rows(child))
            elif name in {"table:table-rows", "table:table-row-group"}:
                yield from self._rows(child)

    def table(self, table, flow: Flow) -> None:
        rows, header, trailing = [], False, 0
        for node, in_header in self._rows(table):
            if node.get(q("table:visibility"), "visible") != "visible":
                self._hide(node)
                continue
            row = self._row(node)
            repeat = whole(node.get(q("table:number-rows-repeated")))
            if not any(cell[0].blocks or cell[1] > 1 or cell[2] > 1 for cell in row) and repeat > 1:
                trailing += repeat          # an empty rest of the sheet: written only if something follows
                continue
            header = header or in_header and not rows
            self._count_cells((trailing + repeat) * max(1, len(row)))
            rows.extend([[]] * trailing + [row] * repeat)
            trailing = 0
        flow.table(rows, header=header)

    def _count_cells(self, count: int) -> None:
        self.cells += count
        if self.cells > MAX_CELLS:
            raise self.package.limit("too many table cells.")

    def _row(self, node) -> list[tuple[Flow, int, int]]:
        row, empty = [], 0
        for cell in node:
            repeat = whole(cell.get(q("table:number-columns-repeated")))
            if name_of(cell) == "table:covered-table-cell":
                self._hide(cell)
                continue
            if name_of(cell) != "table:table-cell":
                continue
            content = Flow(inline=True)
            self.blocks(cell, content)
            height, width = (whole(cell.get(q(f"table:number-{kind}-spanned"))) for kind in ("rows", "columns"))
            if repeat > 1 and not content.blocks and height == width == 1:
                empty += repeat             # an empty rest of the row
                continue
            if empty + repeat > MAX_SPAN:
                raise self.package.limit("a table row repeats too many cells.")
            self._count_cells(empty + repeat)
            row.extend([(Flow(inline=True), 1, 1)] * empty + [(content, height, width)] * repeat)
            empty = 0
        # Repeated empty cells at the end are the rest of a sheet, or a few real columns.
        return row + [(Flow(inline=True), 1, 1)] * (empty if empty <= 64 else 0)

    # -- shapes ------------------------------------------------------------------

    def shape(self, node, flow: Flow) -> None:
        name = name_of(node)
        if name in {"draw:g", "draw:a"}:
            for child in node:
                if name_of(child) in _SHAPES:
                    self.shape(child, flow)
        elif name == "draw:frame":
            self._frame(node, flow)
        elif name == "draw:control":
            self.omitted["form_control"] += 1
        elif name != "draw:page-thumbnail":
            self.blocks(node, flow)

    def _frame(self, frame, flow: Flow) -> None:
        # The children of a frame are the same thing in several forms, the best one first.
        parts = {name_of(child): child for child in reversed(frame)}
        for name in ("draw:text-box", "table:table"):
            if name in parts:
                self.block(parts[name], flow)
                return
        if "draw:object" in parts:
            self._object(parts["draw:object"], flow)
        elif "draw:object-ole" in parts:
            self.omitted["object"] += 1
        elif parts.keys() & {"draw:plugin", "draw:applet", "draw:floating-frame"}:
            self.omitted["media"] += 1
        elif "draw:image" in parts:
            self.omitted["image"] += 1

    def _object(self, node, flow: Flow) -> None:
        """An embedded chart or formula of the same package, read once and written wherever it stands."""
        path = posixpath.normpath(posixpath.join(node.get(q("xlink:href"), ""), "content.xml"))
        if len(node):
            root = node[0]
        elif path in self.objects:
            flow.extend(self.objects[path])
            return
        else:
            root = self.package.xml(path)
        result = self.objects[path] = Flow(inline=flow.inline)      # known before it is read: it may contain itself
        chart = None if root is None else next(root.iter(q("chart:chart")), None)
        if chart is not None:
            for title in chart.findall(q("chart:title")):
                self.blocks(title, result)
            tables = chart.findall(q("table:table"))
            for table in tables:
                self.table(table, result)
            self.omitted["chart"] += not tables
        elif root is not None and name_of(root) == "math:math":
            for note in list(root.iter(q("math:annotation"))):
                note.getparent().remove(note)
            result.para(" ".join(" ".join(root.itertext()).split()))
            self.omitted["equation"] += 1
        else:
            self.omitted["object"] += 1
        flow.extend(result)

    # -- properties ----------------------------------------------------------------

    def properties(self) -> dict:
        meta = self.package.xml("meta.xml")

        def value(name: str) -> str:
            node = None if meta is None else next(meta.iter(q(name)), None)
            return "" if node is None else "".join(node.itertext())

        return {"title": value("dc:title"), "authors": [value("meta:initial-creator") or value("dc:creator")],
                "created": value("meta:creation-date"), "modified": value("dc:date")}


@bounded("odt")
def parse_odt(content: bytes) -> dict:
    """Read an OpenDocument text: headings, lists, tables, notes, links and text boxes in the order of the text."""
    reader, flow = OdfReader(Package(content, "odt")), Flow()
    body = reader.root.find(f"{q('office:body')}/{q('office:text')}")
    if body is None:
        raise reader.package.damaged("the document has no text part.")
    reader.blocks(body, flow)
    return finish(flow, "odt", notes=reader.notes, links=reader.links, omitted=reader.omitted,
                  heading=reader.first_heading, **reader.properties())
