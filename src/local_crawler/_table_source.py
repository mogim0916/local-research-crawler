"""Visible cells and bounded coordinates for explicit HTML tables in stored Markdown."""

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from itertools import groupby
import re

from .errors import VisualUnavailable
from .html_visibility import _body_chrome, _body_restricted, _disclosure_restricted
from .html_tree import parse_decoded_html
from .source_visibility import _static_hide_rules, _style_can_hide

TABLE_MARKUP = re.compile(r"<table(?=[\s/>])", re.I)
MAX_TABLE_MARKDOWN_CHARS = 2 * 1024 * 1024
_MAX_STRUCTURAL_TAGS = 8192
_MAX_CELL_CHARS = 16 * 1024
_MAX_TABLE_COLUMNS = 512
_MARKER = "data-local-crawler-source-table"
_GROUP = frozenset(("thead", "tbody", "tfoot"))
_CELL = frozenset(("td", "th"))
_STRUCTURE = _GROUP | _CELL | {"table", "tr", "caption"}
_PARENT = {
    "tr": _GROUP | {"table"}, "td": {"tr"}, "th": {"tr"},
    "caption": {"table"}, **{group: {"table"} for group in _GROUP},
}
_NON_TEXT = frozenset(("code", "pre", "math", "sup", "sub", "kbd", "samp", "script",
                       "style", "template", "textarea", "head", "iframe", "img", "svg"))
_BREAK = frozenset(("address", "article", "blockquote", "br", "div", "dl", "dt", "dd", "hr",
                    "li", "ol", "p", "section", "ul", "h1", "h2", "h3", "h4", "h5", "h6"))
_OTHER_HIDDEN = frozenset(("button", "form", "input", "select", "option"))
_URL_LITERAL = re.compile(r"\b(?:https?://|ftp://|www\.)[^\s\x00]+", re.I)
_CODE_LITERAL = re.compile(r"(\x60+)[^\n]*?\1")
_STYLE_MARKUP = re.compile(r"(<\s*/?\s*)style(?=[\s/>])", re.I)


def _restricted(node):
    # Reuse the same static access/visibility markers as source extraction.
    return (node.tag in _OTHER_HIDDEN
            or _body_restricted(node, authored=True)
            or _disclosure_restricted(node)
            or _body_chrome(node))


class _AuthoredStyles:
    """Expose real HTML stylesheet nodes to the existing CSS rule collector."""

    def __init__(self, tree):
        self.tree = tree

    def iter(self, tag):
        for style in self.tree.iter(tag):
            if not any(node.tag in {"code", "pre", "math", "template", "noscript", "textarea"}
                       for node in style.iterancestors()):
                yield style


class TableVisibility:
    def __init__(self, tree, markdown, parser, protected_tex):
        # Markdown block parsing can promote a line of display TeX to raw
        # HTML. Remove its style tags from the rule-collection tree only.
        if ("$" in markdown or "\\" in markdown) and _STYLE_MARKUP.search(markdown):
            css_source = protected_tex.sub(
                lambda match: _STYLE_MARKUP.sub(r"\1xmath", match.group()), markdown)
            if css_source != markdown:
                tree = parse_decoded_html(parser.render(css_source))
        try:
            self.rules = _static_hide_rules(_AuthoredStyles(tree)) if tree is not None else None
        except VisualUnavailable:
            self.rules = None

    def restricted(self, node):
        return (self.rules is None or _restricted(node)
                or bool(self.rules and _style_can_hide((node,), self.rules)))

    def visible(self, node):
        return not any(self.restricted(item) or item.tag in _NON_TEXT
                       for item in (node, *node.iterancestors()))

    def complete(self, node):
        return self.visible(node) and not any(self.restricted(child) for child in node.iterdescendants()
                                              if isinstance(child.tag, str))


def _cell_text(cell, protected_tex, visibility):
    parts = []

    def visit(node, depth):
        if not isinstance(node.tag, str):
            return
        if (depth >= 48 or node.tag in _NON_TEXT or node.tag == "table"
                or visibility.restricted(node)):
            parts.append("\x00")
            return
        if node.tag in _BREAK:
            parts.append("\n")
        parts.append(node.text or "")
        for child in node:
            visit(child, depth + 1)
            parts.append(child.tail or "")
        if node.tag in _BREAK:
            parts.append("\n")

    visit(cell, 0)
    value = "".join(parts)
    if len(value) > _MAX_CELL_CHARS:
        return ""
    value = _URL_LITERAL.sub("\x00", _CODE_LITERAL.sub("\x00", protected_tex.sub("\x00", value)))
    # Whitespace within a cell does not end an authored phrase. Each cell
    # is kept separate from its neighbors and from protected descendants.
    return "\n".join(" ".join(line.split()) for line in value.split("\n")).strip()


def _rendered_rows(table):
    return table.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")


def visible_cells(table, protected_tex, visibility):
    """Project direct cells of an authored rendered table, never attributes."""
    if not visibility.visible(table):
        return
    for row in _rendered_rows(table):
        if visibility.visible(row):
            for cell in row.xpath("./th|./td"):
                if value := _cell_text(cell, protected_tex, visibility):
                    yield value


@dataclass
class _Element:
    tag: str
    start: int
    open_end: int
    end: int = 0
    content_end: int = 0
    children: list = field(default_factory=list)
    invalid: bool = False

    @property
    def span(self):
        return self.start, self.end


class _TableMarkup(HTMLParser):
    """Keep explicit token bounds. Browser error recovery cannot supply coordinates."""
    def __init__(self, text):
        super().__init__()
        self.text = text
        self.lines = _line_offsets(text)
        self.tables = []
        self.stack = []
        self.count = 0
        self.depth = 0

    def _offset(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag not in _STRUCTURE or tag != "table" and not self.depth:
            return
        self.count += 1
        if self.count > _MAX_STRUCTURAL_TAGS:
            raise _MarkupLimit
        start = self._offset()
        node = _Element(tag, start, start + len(self.get_starttag_text()))
        if tag == "table":
            if not self.depth:
                self.tables.append(node)
                self.stack = [node]
            else:
                self.stack[0].invalid = True
            self.depth += 1
            return
        if self.depth != 1:
            return
        parent = self.stack[-1]
        if parent.tag not in _PARENT[tag]:
            self.stack[0].invalid = True
            return
        parent.children.append(node)
        self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        if tag in _STRUCTURE and self.depth:
            self.stack[0].invalid = True

    def handle_endtag(self, tag):
        if tag not in _STRUCTURE or not self.depth:
            return
        if tag == "table":
            self.depth -= 1
            if self.depth:
                return
            if len(self.stack) != 1:
                self.stack[0].invalid = True
            node = self.stack[0]
            self.stack = []
        elif self.depth != 1:
            return
        elif self.stack[-1].tag != tag:
            self.stack[0].invalid = True
            return
        else:
            node = self.stack.pop()
        start = self._offset()
        node.content_end = start
        node.end = self.text.index(">", start) + 1
        if not re.fullmatch(r"</" + tag + r"\s*>", self.text[start:node.end], re.I):
            node.invalid = True


class _MarkupLimit(Exception):
    pass


def _line_offsets(text):
    return [0, *(match.end() for match in re.finditer(r"\n", text))]


@dataclass(frozen=True)
class Cell:
    span: tuple[int, int]
    plain_span: tuple[int, int] | None
    text: str
    id: str
    header: bool
    headers: tuple[str, ...] | None
    scope: str
    rowspan: int
    colspan: int
    available: bool
    formatted_span: tuple[int, int] | None = None

    @property
    def quote_span(self):
        return self.plain_span or self.formatted_span


@dataclass(frozen=True)
class Row:
    span: tuple[int, int]
    group: tuple[str, int]
    cells: tuple[Cell, ...]
    header: bool
    available: bool


@dataclass(frozen=True)
class Caption:
    span: tuple[int, int]
    plain_span: tuple[int, int] | None
    text: str
    formatted_span: tuple[int, int] | None = None

    @property
    def quote_span(self):
        return self.plain_span or self.formatted_span


@dataclass(frozen=True, eq=False)
class Slot:
    row: Row
    cell: Cell
    top: int
    left: int

    @property
    def bottom(self):
        return self.top + self.cell.rowspan

    @property
    def right(self):
        return self.left + self.cell.colspan


class HeaderMap:
    def __init__(self, rows, column_groups):
        self.rows = rows
        self.column_groups = column_groups
        self.ids = {}
        self.columns = []
        self.row_groups = {}
        self.leading_headers = set()
        data_groups = set()
        for number, (row, cells, _) in enumerate(rows):
            if row.header and row.group not in data_groups:
                self.leading_headers.add(number)
            elif not row.header:
                data_groups.add(row.group)
            for slot in cells:
                cell = slot.cell
                if cell.id:
                    self.ids[cell.id] = slot if cell.header and cell.id not in self.ids else None
                if cell.scope == "rowgroup" and cell.header:
                    self.row_groups.setdefault(row.group, []).append(slot)
                elif cell.header and (cell.scope in {"col", "colgroup"} or (row.header and cell.scope == "")):
                    self.columns.append(slot)
                elif number == 0 and row.header and not cell.header:
                    # Keep the source reference for legacy visual header rows.
                    self.columns.append(slot)

    def _column_span(self, header):
        if header.cell.scope != "colgroup":
            return header.left, header.right
        return next(((left, right) for left, right in self.column_groups
                     if left <= header.left < header.right <= right), None)

    def applicable(self, slot):
        """Bind the data cell to its actual headers, or withhold an ambiguous association."""
        if slot.cell.headers is not None:
            headers = self._explicit(slot.cell.headers)
            for header in headers or ():
                scope = header.cell.scope
                if scope == "row" or not scope and not header.row.header:
                    if not header.top <= slot.top < header.bottom:
                        return None
                elif scope == "rowgroup" and header.row.group != slot.row.group:
                    return None
                elif scope in {"col", "colgroup"}:
                    bounds = self._column_span(header)
                    if not bounds or bounds[0] >= slot.right or bounds[1] <= slot.left:
                        return None
            return headers
        number = slot.top
        matches = {}
        for header in self.columns:
            if header.top >= number:
                break
            scope = header.cell.scope
            if (scope == "" and header.row.group != slot.row.group
                    and header.row.group[0] != "thead" and header.top != 0):
                continue
            bounds = self._column_span(header)
            if bounds is None:
                if header.left < slot.right:
                    return None
                continue
            left, right = bounds
            if left >= slot.right or right <= slot.left:
                continue
            if scope == "" and header.top not in self.leading_headers:
                return None
            matches[header] = (left, right)
        _, cells, owners = self.rows[number]
        candidates = (*owners, *cells, *self.row_groups.get(slot.row.group, ()))
        for header in candidates:
            if not header.cell.header or header.top > number:
                continue
            scope = header.cell.scope
            if scope == "rowgroup" and header.left < slot.right:
                if header.row.group[0] == "table":
                    return None
                matches[header] = None
            if header.right > slot.left:
                continue
            if scope == "row":
                matches[header] = None
            if scope == "" and not header.row.header:
                if any(prior.left < header.left and not prior.cell.header for prior in self.rows[header.top][1]):
                    return None
                matches[header] = None
        return matches

    def _explicit(self, names):
        matches = {}
        active = set()
        stack = [(name, False) for name in reversed(names)]
        while stack:
            name, visited = stack.pop()
            header = self.ids.get(name)
            if header is None or len(matches) > 128:
                return None
            if visited:
                active.remove(header)
                matches[header] = None
            elif header in active:
                return None
            elif header not in matches:
                active.add(header)
                stack.append((name, True))
                stack.extend((child, False) for child in reversed(header.cell.headers or ()))
        return matches


@dataclass(frozen=True)
class Table:
    span: tuple[int, int]
    rows: tuple[Row, ...] = ()
    caption: Caption | None = None
    withheld: tuple[tuple[int, int], ...] = ()
    column_groups: tuple[tuple[int, int], ...] = ()
    quoted: bool = False

    def layout(self):
        """Locate actual occupied columns before interpreting any header labels."""
        following = Counter()
        for row in reversed(self.rows):
            following[row.group] += 1
            if any(not cell.colspan or not 1 <= cell.rowspan <= following[row.group] for cell in row.cells):
                return None
        rows, owners, current_group = [], (), None
        for number, row in enumerate(self.rows):
            owners = tuple(slot for slot in owners if slot.bottom > number and row.group == current_group)
            column, cells = 0, []
            for cell in row.cells:
                for owner in owners:
                    if owner.left <= column < owner.right:
                        column = owner.right
                slot = Slot(row, cell, number, column)
                if slot.right > _MAX_TABLE_COLUMNS or any(column < owner.left < slot.right for owner in owners):
                    return None
                cells.append(slot)
                column = slot.right
            rows.append((row, tuple(cells), owners))
            owners = tuple(sorted((*owners, *(slot for slot in cells if slot.cell.rowspan > 1)),
                                  key=lambda slot: slot.left))
            current_group = row.group
        return HeaderMap(rows, self.column_groups)


def _span_value(node, key):
    value = node.get(key, "1").strip()
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,2}", value) else 0


_LABEL_WRAPPER = re.compile(
    r"^\s*<(?P<tag>b|strong|p|span|em|a)(?:\s+[^<>]*)?>(?P<text>[\s\S]*)</(?P=tag)>\s*$", re.I,
)
_FORMATTING = re.compile(r"</?(?:b|strong|i|span|em)>", re.I)


def _plain_span(source, start, end, visible):
    """Locate a simple visible label with its unambiguous source spelling."""
    if not visible:
        return None
    for _ in range(6):
        value = source[start:end]
        if value.strip() == visible and "<" not in value:
            return start, end
        wrapper = _LABEL_WRAPPER.fullmatch(value)
        if not wrapper:
            return None
        end = start + wrapper.end("text")
        start += wrapper.start("text")
    return None


def _formatted_span(source, start, end, visible):
    """Quote source spelling, without treating formatted offsets as plain text."""
    if not visible or "\x00" in visible or end - start > _MAX_CELL_CHARS:
        return None
    body = _FORMATTING.sub("", source[start:end])
    if "<" not in body and " ".join(unescape(body).split()) == visible:
        return start, end
    return None


def _column_groups(table):
    groups, left = [], 0
    for group in table.xpath("./colgroup"):
        columns = group.xpath("./col")
        width = (sum(_span_value(column, "span") for column in columns)
                 if columns else _span_value(group, "span"))
        if not width or any(not _span_value(column, "span") for column in columns):
            return ()
        groups.append((left, left + width))
        left += width
    return tuple(groups)


def _read_table(table, dom, source, position, protected_tex, visibility):
    span = tuple(position(offset) for offset in table.span)
    if not visibility.visible(dom):
        return Table(span, withheld=(span,))

    def uncertain_structure():
        return Table(span, withheld=() if visibility.complete(dom) else (span,))

    if table.invalid or any(element.invalid for element in table.children):
        return uncertain_structure()
    flat = [(row, (element.tag, element.start)) for element in table.children if element.tag in _GROUP
            for row in element.children]
    flat.extend((element, ("table", table.start)) for element in table.children if element.tag == "tr")
    flat.sort(key=lambda entry: entry[0].start)
    rendered = _rendered_rows(dom)
    if not flat or len(flat) != len(rendered):
        return uncertain_structure()
    rows, direct_group = [], table.start
    for number, ((row, group), node) in enumerate(zip(flat, rendered, strict=True)):
        cell_nodes = node.xpath("./th|./td")
        if (row.invalid or not row.children or len(row.children) != len(cell_nodes)
                or node.getparent().tag != group[0]):
            return uncertain_structure()
        cells = []
        for raw, cell in zip(row.children, cell_nodes, strict=True):
            if not raw.end or raw.invalid or raw.tag != cell.tag:
                return uncertain_structure()
            visible = _cell_text(cell, protected_tex, visibility) if visibility.visible(cell) else ""
            content_span = position(raw.open_end), position(raw.content_end)
            plain_span = _plain_span(source, *content_span, visible)
            formatted = None if plain_span else _formatted_span(source, *content_span, visible)
            header_ids = cell.get("headers")
            scope = cell.get("scope", "").strip().lower()
            if scope not in {"row", "col", "rowgroup", "colgroup"}:
                scope = ""
            cells.append(Cell(tuple(position(offset) for offset in raw.span), plain_span, visible,
                              cell.get("id", ""), cell.tag == "th",
                              tuple(header_ids.split()) if header_ids is not None else None, scope,
                              _span_value(cell, "rowspan"), _span_value(cell, "colspan"),
                              visibility.complete(cell), formatted))
        if group[0] == "table":
            if rows and rows[-1].group[0] != "table":
                direct_group = row.start
            group = "table", direct_group
        header = (group[0] == "thead" or number == 0 and all(
            cell.tag == "th" or cell.xpath("./b|./strong|./p/b|./p/strong") for cell in cell_nodes)
            or all(cell.header for cell in cells))
        rows.append(Row(tuple(position(offset) for offset in row.span), group, tuple(cells),
                        header, visibility.complete(node)))
    captions = [item for item in table.children if item.tag == "caption"]
    dom_captions = dom.xpath("./caption")
    caption = None
    withheld = [row.span for row in rows if not row.available]
    if len(captions) == len(dom_captions) == 1:
        raw_caption, dom_caption = captions[0], dom_captions[0]
        caption_span = tuple(position(offset) for offset in raw_caption.span)
        if visibility.complete(dom_captions[0]):
            text = _cell_text(dom_caption, protected_tex, visibility)
            content_span = position(raw_caption.open_end), position(raw_caption.content_end)
            plain_span = _plain_span(source, *content_span, text)
            formatted = None if plain_span else _formatted_span(source, *content_span, text)
            caption = Caption(caption_span, plain_span, text, formatted)
        else:
            withheld.append(caption_span)
    if not withheld and not visibility.complete(dom):
        withheld.append(span)
    return Table(span, tuple(rows), caption, tuple(withheld), _column_groups(dom),
                 any(parent.tag == "blockquote" for parent in dom.iterancestors()))


def source_tables(markdown, parser, protected_tex):
    """Relate rendered HTML blocks to exact MD ranges without rewriting the stored text."""
    if len(markdown) > MAX_TABLE_MARKDOWN_CHARS or "\r" in markdown.replace("\r\n", ""):
        return None
    marker_name = _MARKER
    if marker_name in markdown.lower():
        marker_name += "-" + sha256(markdown.encode("utf-8")).hexdigest()[:16]
        if marker_name in markdown.lower():
            return None
    env = {}
    tokens = parser.parse(markdown, env)
    source_lines = _line_offsets(markdown)
    marks = {}
    unbound = {}
    count = 0

    def source_block(token):
        start, stop = token.map
        end = source_lines[stop] if stop < len(source_lines) else len(markdown)
        return markdown[source_lines[start]:end].replace("\r\n", "\n")

    for token in tokens:
        for child in token.children or ():
            if child.type == "html_inline" and TABLE_MARKUP.match(child.content):
                marker = str(len(unbound))
                start, end = token.map
                unbound[marker] = source_lines[start], source_lines[end] if end < len(source_lines) else len(markdown)
                child.content = child.content[:6] + f' {marker_name}="u{marker}"' + child.content[6:]

    for level, run in groupby(tokens, key=lambda token: token.level if token.type == "html_block" else None):
        if level is None:
            continue
        blocks = list(run)
        if not any(TABLE_MARKUP.search(token.content) for token in blocks):
            continue
        start, stop = blocks[0].map[0], blocks[-1].map[1]
        end = source_lines[stop] if stop < len(source_lines) else len(markdown)
        bound = level == 0 and all(source_block(token).rstrip("\n") == token.content.rstrip("\n") for token in blocks)
        if bound:
            original = markdown[source_lines[start]:end].replace("\r\n", "\n")
        else:
            # Container markers have no reliable per-tag source positions.
            # Bind the HTML block's containing source range for withholding only.
            original = "\n".join(token.content for token in blocks)
        scanner = _TableMarkup(original)
        try:
            scanner.feed(original)
            scanner.close()
        except _MarkupLimit:
            return None
        count += scanner.count
        if count > _MAX_STRUCTURAL_TAGS:
            return None
        if not scanner.tables:
            continue
        for table in reversed(scanner.tables):
            if bound:
                marker = str(len(marks))
                marks[marker] = table, scanner.lines, start
            else:
                label = str(len(unbound))
                unbound[label] = source_lines[start], end
                marker = "u" + label
            edge = table.start + len("<table")
            original = original[:edge] + f' {marker_name}="{marker}"' + original[edge:]
        blocks[0].content = original
        for token in blocks[1:]:
            token.content = ""
    if not marks and not unbound:
        return ()
    tree = parse_decoded_html(parser.renderer.render(tokens, parser.options, env))
    if tree is None or tree.body is None:
        return None
    result = []
    visibility = TableVisibility(tree, markdown, parser, protected_tex)
    for node in tree.body.xpath(f".//table[@{marker_name}]"):
        marker = node.get(marker_name)
        if marker.startswith("u"):
            if not visibility.complete(node):
                span = unbound[marker[1:]]
                result.append(Table(span, withheld=(span,)))
            continue
        table, token_lines, start = marks[marker]

        def position(offset):
            line = bisect_right(token_lines, offset) - 1
            absolute = start + line
            begin = source_lines[absolute] if absolute < len(source_lines) else len(markdown)
            return begin + offset - token_lines[line]

        if not table.end:
            span = position(table.start), len(markdown)
            result.append(Table(span, withheld=() if visibility.complete(node) else (span,)))
            continue
        result.append(_read_table(table, node, markdown, position, protected_tex, visibility))
    return tuple(result)
