"""Write Markdown from a tree of our own choice.

One walk writes the whole tree (`_html_markdown`). This module decides what the elements that need more than inline
marks become (code, formulas, tables and source-numbered lists) and hands the walk their finished Markdown.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from lxml import etree, html as lxml_html

from .html_dom import (
    _BODY_HEADING, _DISCLOSURE_ATTRIBUTE, _RECOVERED_HTML_ATTRS, _SPACE, _TABLE_ELEMENTS,
    _classes, _drop, _first, _recovered_html,
)
from .html_visibility import _recovery_restricted

_SIMPLE_TABLE_INLINE = frozenset(
    "a abbr b bdi bdo br cite code data del dfn em font i img ins kbd label mark nobr q s samp small span strike strong"
    " sub sup time tt u var wbr".split())
_ADJ_LINK_OPEN = frozenset("([{\"'“‘「『〈《【")
_ADJ_LINK_CLOSE = frozenset(".,;:!?)]}\"'”’」』〉》】·|/—–-")
_BACKTICKS = re.compile(r"`+")
_MAX_GRID_CELLS = 100_000


def _separate_adjacent_links(content) -> None:
    """Keep a space between directly adjacent sibling links so their labels do not run together."""
    for anchor in content.xpath(".//a[@href][not(ancestor::pre or ancestor::code)]"):
        if anchor.tail:
            continue
        nxt = anchor.getnext()
        if nxt is None or nxt.tag != "a" or "href" not in nxt.attrib:
            continue
        left = _SPACE.sub(" ", anchor.text_content()).strip()
        right = _SPACE.sub(" ", nxt.text_content()).strip()
        if not left or not right:
            continue
        if left[-1] in _ADJ_LINK_OPEN or right[0] in _ADJ_LINK_CLOSE:
            continue
        anchor.tail = " "


def _preserve_block_heading_links(content) -> None:
    # A linked resource card can wrap a real heading plus descriptive blocks.
    # Markdown links cannot wrap headings, so link the original heading label.
    for card in content.xpath(f".//a[@href][.//*[{_BODY_HEADING}]]"
                              "[not(.//a or ancestor::pre or ancestor::code)]"):
        headings = card.xpath(f".//*[{_BODY_HEADING}]")
        if len(headings) != 1:
            continue
        heading = headings[0]
        link = lxml_html.Element("a", href=card.get("href"))
        link.text, heading.text = heading.text, None
        link.extend(list(heading))
        heading.append(link)
        card.drop_tag()


# -- tables --------------------------------------------------------------------

_ROWS = "./tr|./thead/tr|./tbody/tr|./tfoot/tr"


def _layout_table(table) -> bool:
    """A table that only arranges the page: it holds other tables, or whole blocks and no labels."""
    if table.get("role", "").strip().lower() in {"presentation", "none"}:
        return True
    if table.xpath("./caption|./thead|./tr/th|./tbody/tr/th|./tfoot/tr/th"
                   "|./tr/td[@scope]|./tbody/tr/td[@scope]|./tfoot/tr/td[@scope]"):
        return False
    if table.find(".//table") is not None:
        # Preserve an outer wrapper around a nested scope-labelled table so citations keep scope=.
        return table.find(".//table//*[@scope]") is None
    rows = table.xpath("./tr|./tbody/tr")
    cells = table.xpath("./tr/td|./tbody/tr/td")
    if not cells:
        return False
    if len(rows) == 1 or len(cells) == len(rows):
        return True
    blocks = sum(cell.find(".//h1") is not None or cell.find(".//h2") is not None or cell.find(".//h3") is not None
                 or cell.find(".//ul") is not None or len(cell.findall(".//p")) > 2 for cell in cells)
    return 3 * blocks >= len(cells)


def _unwrap_layout_tables(content) -> int:
    """Turn arrangement tables into plain blocks, so their text reads as text. Data and code tables stay."""
    chosen = [table for table in content.iter("table")
              if not table.xpath("ancestor::pre|ancestor::code") and _layout_table(table)
              and _numbered_code(table) is None]
    for table in chosen:
        for part in table.xpath("./tr|./tbody|./tbody/tr|./tfoot|./tfoot/tr|./tr/td|./tbody/tr/td|./tfoot/tr/td"):
            part.tag = "div"
            for name in ("rowspan", "colspan"):
                part.attrib.pop(name, None)
        for part in table.xpath("./colgroup|./col"):
            _drop(part)
        table.tag = "div"
    return len(chosen)


def _has_real_span(table) -> bool:
    """True if any cell directly belonging to table spans more than one row or column (or is invalid/0)."""
    return any(cell.get(name) is not None and cell.get(name).strip() != "1"
               for row in table.xpath(_ROWS) for cell in row for name in ("rowspan", "colspan"))


def _block_parts(cell) -> int:
    """Separate pieces of text in a cell: more than one cannot be told apart on a single pipe-table line."""
    parts, open_text = 0, False
    for event, node in etree.iterwalk(cell, events=("start", "end")):
        inline = not isinstance(node.tag, str) or node is cell or node.tag in _SIMPLE_TABLE_INLINE
        if not inline:
            open_text = False
        text = node.text if event == "start" else node.tail if node is not cell else None
        if text and text.strip() and not open_text:
            parts, open_text = parts + 1, True
    return parts


def _simple_markdown_table(table) -> bool:
    """True when table can be rendered as a faithful GFM pipe table without losing spans, scope or structure."""
    if (table.find("./caption") is not None or table.find(".//table") is not None
            or table.find(".//*[@scope]") is not None or table.find(".//*[@headers]") is not None
            or _has_real_span(table)):
        return False
    rows = [[cell for cell in row if isinstance(cell.tag, str)] for row in table.xpath(_ROWS)]
    rows = [row for row in rows if row]
    if not rows or len({len(row) for row in rows}) != 1:
        return False
    # Either one header row over data rows (each may name itself in its first cell), or no header cells at all.
    head = {cell.tag for cell in rows[0]}
    labelled = head == {"th"} and len(rows) > 1
    if not (labelled or head == {"td"}) or any(cell.tag != "td" for row in rows[1:] for cell in row[labelled:]):
        return False
    for row in rows:
        for cell in row:
            for node in cell.iterdescendants():
                if not isinstance(node.tag, str):
                    continue
                if node.tag not in _SIMPLE_TABLE_INLINE and node.tag not in {"div", "p"}:
                    return False
                if node.tag == "code" and node.get("data-tex"):
                    return False
            if _block_parts(cell) > 1:
                return False
    return True


# A table may be kept as citable source HTML only if every part of it, and everything around it, is ordinary
# public page text. The judgement needs the page before anything is cut away, so it is noted on the table.
_CITABLE = "data-local-crawler-citable"
_UNCITABLE_ANCESTORS = frozenset(
    "li blockquote aside nav header footer form template dialog pre code".split())
_UNCITABLE_CONTENT = frozenset("table svg math pre iframe object embed video audio canvas".split())
_UNQUOTABLE_CELL_CONTENT = frozenset("a code kbd samp".split())     # a labelled cell is quoted letter by letter
_CHROME_WORDS = frozenset(
    "menu nav navigation gnb lnb snb footer sidebar related recommend recommended recommendations drawer breadcrumb"
    " collapse collapsed toggle toggled blind hidden popup modal sitemap".split())
_NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+(?!\d{3})")      # "menu4849" is the number of a page


def _chrome_named(node) -> bool:
    """Whether a class or id says that this is a menu, a side column or something folded away."""
    for token in f"{node.get('class', '')} {node.get('id', '')}".split():
        if not token.lower().startswith(("has-", "with-", "no-")) and _CHROME_WORDS.intersection(
                word.lower() for word in _NAME_WORDS.findall(token)):
            return True
    return False


# Without attributes or embedded style rules, nothing can mark one of these as other than public text.
_PLAIN_TAGS = frozenset("a b br caption div em i li ol p span strong sub sup table tbody td tfoot th thead tr ul".split())


def _withheld(node, visibility) -> bool:
    if not node.attrib and node.tag in _PLAIN_TAGS and visibility.rules == []:
        return False
    return (node.tag not in {"html", "body"} and (visibility.restricted(node) or _chrome_named(node))
            or _recovery_restricted(node) or "onclick" in node.attrib
            or "url(" in node.get("style", "").lower())


def _consistent_labels(table) -> bool:
    """A scope must label its header cell the way its row reads, and once rows are labelled, all of them are."""
    labelled = table.find(".//*[@scope]") is not None
    for row in table.xpath(_ROWS):
        data = any(cell.tag == "td" for cell in row)
        for cell in row.findall("th"):
            scope = cell.get("scope", "").strip().lower()
            if not data and not scope:
                continue
            if labelled and (scope not in {"row", "col", "rowgroup", "colgroup"} or scope == "row" and not data
                    or scope in {"col", "colgroup"} and data):
                return False
    return True


def _labelled(table) -> bool:
    return table.find(".//*[@scope]") is not None or table.find(".//*[@headers]") is not None


def _data_table(table) -> bool:
    """A table with headings of its own; a bare grid around another table only places it."""
    return bool(table.xpath("./caption|./thead|./tr/th|./tbody/tr/th|./tfoot/tr/th"))


def _citable(table, visibility) -> bool:
    # A read-only page may wrap everything in a form; cell citations (labelled tables) still refuse that.
    refused_around = _UNCITABLE_ANCESTORS if _labelled(table) else _UNCITABLE_ANCESTORS - {"form"}
    if any(node.tag in refused_around or node.tag == "table" and _data_table(node)
           for node in table.iterancestors()):
        return False
    if any(_withheld(node, visibility) for node in (table, *table.iterancestors())
           if node.tag != "form" or _labelled(table)):
        return False
    refused = _UNCITABLE_CONTENT | (_UNQUOTABLE_CELL_CONTENT if _labelled(table) else frozenset())
    for node in table.iterdescendants():
        if isinstance(node.tag, str) and (node.tag in refused or "data-tex" in node.attrib
                                          or _withheld(node, visibility)):
            return False
    return _consistent_labels(table)


def _fingerprint(table) -> str:
    """The text and cells of a table: any part left out after the check changes it."""
    cells = sum(1 for _ in table.iter("td", "th"))
    return f"{cells}:{hash(''.join(''.join(table.itertext()).split()))}"


def mark_source_tables(root) -> None:
    """Note, on the page as published, which tables may later be kept as source HTML."""
    tables = list(root.iter("table"))
    if not tables:
        return
    from ._table_source import TableVisibility    # loaded only for pages with tables

    visibility = TableVisibility(root, "", None, None)
    for table in tables:
        table.attrib.pop(_CITABLE, None)    # a page cannot mark its own tables
    plain = [table for table in tables if table.find(".//table") is None]
    marks = {table: _fingerprint(table) for table in plain}
    copies = Counter(marks.values())
    for table, mark in marks.items():
        if copies[mark] == 1 and _citable(table, visibility):
            table.set(_CITABLE, mark)


_CLEAN_ATTRS = frozenset("id name href src alt title class colspan rowspan scope headers width height lang dir".split())
_PLAIN_ATTRS = frozenset(("colspan", "rowspan", "scope", "headers", "href", "src", "alt", "id"))


def _source_attribute(node, attribute, list_attributes) -> bool:
    return (attribute in _CLEAN_ATTRS
            or (list_attributes and node.tag in {"li", "ol"} and attribute in _RECOVERED_HTML_ATTRS[node.tag])
            or (node.tag == "details" and bool(node.get(_DISCLOSURE_ATTRIBUTE))
                and attribute in {_DISCLOSURE_ATTRIBUTE, "open"}))


def _serialized(table) -> str:
    for cell in table.iter(*_TABLE_ELEMENTS):
        if cell.text is None and not len(cell):
            cell.text = ""    # <th/> would leave the cell open in HTML and shift the labels that follow
    markup = etree.tostring(table, encoding="unicode", with_tail=False)
    # XML serialization escapes the CR of CRLF source lines; a blank line would end the HTML block.
    return re.sub(r"\n[ \t\r]*\n", "\n", markup.replace("&#13;\n", "\n"))


def _strip_attributes(table, list_attributes: bool) -> None:
    for node in table.iter():
        for attribute in list(node.attrib):
            if not _source_attribute(node, attribute, list_attributes):
                del node.attrib[attribute]


def labelled_table_html(table) -> str:
    """A labelled table as the page wrote it, without styling: citations compare it with the source."""
    table = copy.deepcopy(table)
    _strip_attributes(table, True)
    for node in table.iter():
        if node.tag not in _TABLE_ELEMENTS and node.tag not in {"col", "colgroup"}:
            node.attrib.pop("class", None)
    return _serialized(table)


def _plain_table_html(table) -> str:
    """The table's cells and spans without its styling and source line wrapping."""
    table = copy.deepcopy(table)
    for node in table.iter():
        if not isinstance(node.tag, str):
            continue
        for name in set(node.attrib) - _PLAIN_ATTRS:
            del node.attrib[name]
        if node.tag not in {"pre", "code"} and not any(
                parent.tag in {"pre", "code"} for parent in node.iterancestors()):
            node.text = re.sub(r"\s*[\r\n]\s*", "\n", node.text) if node.text else node.text
            node.tail = re.sub(r"\s*[\r\n]\s*", "\n", node.tail) if node.tail and node is not table else node.tail
    return _serialized(table)


def _exported_table_html(table) -> str:
    """Exported documents: drop layout wrappers and keep each row on one line."""
    table = copy.deepcopy(table)
    for inline in table.xpath(".//span[not(@id)]"):
        inline.drop_tag()
    for row in table.xpath(".//tr"):
        for node in row.iter():
            if node.tag in {"pre", "code"} or any(parent.tag in {"pre", "code"} for parent in node.iterancestors()):
                continue
            if node.text:
                node.text = re.sub(r"[ \t\r\n]+", " ", node.text)
            if node.tail:
                node.tail = re.sub(r"[ \t\r\n]+", " ", node.tail)
        row.tail = "\n"
    return _recovered_html(table).replace("&#13;\n", "\n")


def _span(cell, name) -> int:
    value = cell.get(name, "").strip()
    return max(1, min(100, int(value))) if value.isdecimal() and len(value) < 6 else 1


def _pipe_table(table, writer) -> str:
    """A GFM table. Merged cells are written once and leave the places they cover empty."""
    tags = frozenset(("table", "tr", "_inline"))
    grid, covered, head, filled = [], {}, False, 0     # covered: column -> rows still taken from above
    for number, row in enumerate(table.xpath(_ROWS)):
        line, column = [], 0
        cells = [cell for cell in row if cell.tag in {"td", "th"}]
        for cell in cells:
            while covered.get(column):
                covered[column] -= 1
                line.append("")
                column += 1
            text = writer.write(cell, tags, children_only=True).strip().replace("\n", " ")
            text = re.sub(r"(?<!\\)\|", r"\\|", _SPACE.sub(" ", text))
            width, height = _span(cell, "colspan"), _span(cell, "rowspan")
            line.extend([text] + [""] * (width - 1))
            if height > 1:
                covered.update(dict.fromkeys(range(column, column + width), height - 1))
            column += width
        for later in sorted(key for key in covered if key >= column and covered[key]):
            line.extend([""] * (later - len(line) + 1))
            covered[later] -= 1
        filled += len(line)
        if filled > _MAX_GRID_CELLS:
            break
        if number == 0:
            head = bool(cells) and all(cell.tag == "th" for cell in cells)
        if any(line):
            grid.append(line)
    caption = table.find("caption")
    label = "" if caption is None else writer.write(caption, tags, children_only=True).strip()
    if not grid:
        return label
    width = max(map(len, grid))
    lines = ["| " + " | ".join(line + [""] * (width - len(line))) + " |" for line in grid]
    divider = "| " + " | ".join(["---"] * width) + " |"
    if head:
        lines.insert(1, divider)
    else:
        lines[:0] = ["| " + " | ".join([""] * width) + " |", divider]
    if label:
        lines[:0] = [label, ""]
    return "\n".join(lines)


# -- code ----------------------------------------------------------------------

_LANGUAGE = re.compile(r"(?:language|lang|highlight-source|highlight-text)-([A-Za-z0-9_+#.-]{1,30})")
_GUTTER_NAME = re.compile(r"line|gutter|(?:^|[-_\s])ln(?:$|[-_\s])", re.I)
_COPY_NAME = re.compile(r"copy|clipboard", re.I)
_CODE_NAME = re.compile(r"highlight|code|source|rouge|hljs|gutter|line|syntax", re.I)
_CODE_LINES = frozenset(("div", "p", "li", "tr"))


def _language(node) -> str:
    near = [*node.findall("./code"), node, *list(node.iterancestors())[:2]]
    for item in near:
        for token in item.get("class", "").split():
            if (match := _LANGUAGE.fullmatch(token)) and match[1].lower() not in {"none", "plaintext"}:
                return match[1]
    return ""


def _code_text(node) -> str:
    """The code as the page shows it: explicit line breaks kept, line numbers and copy buttons left out."""
    parts, last = [], "\n"

    def add(text):
        nonlocal last
        if text:
            parts.append(text)
            last = text[-1]

    walk = etree.iterwalk(node, events=("start", "end"))
    for event, item in walk:
        if not isinstance(item.tag, str):
            if event == "end" and item is not node:
                add(item.tail)
            continue
        if event == "start":
            names = f"{item.get('class', '')} {item.get('data-testid', '')}"
            if item is not node and names.strip():
                text = item.text_content()
                if (_GUTTER_NAME.search(names) and re.fullmatch(r"[\d\s]*\d[\d\s]*", text)
                        or _COPY_NAME.search(names) and len(text.strip()) <= 20):
                    walk.skip_subtree()
                    continue
            if item.tag == "br":
                add("\n")
            elif item.tag in _CODE_LINES and item is not node and last != "\n":
                add("\n")
            add(item.text)
        else:
            if item.tag in _CODE_LINES and item is not node and last != "\n" and not (item.tail or "").startswith("\n"):
                add("\n")
            if item is not node:
                add(item.tail)
    return "".join(parts).replace("\r\n", "\n").replace("\r", "\n")


def _fenced(code: str, language: str = "") -> str:
    fence = "`" * max(3, max((len(run) + 1 for run in _BACKTICKS.findall(code)), default=3))
    return "\n\n" + fence + language + "\n" + code.rstrip("\n") + "\n" + fence + "\n\n"


def _numbered_code(table) -> str | None:
    """Code laid out as a table with a column of line numbers, as one fenced block; None for any other table."""
    rows = [[cell for cell in row if cell.tag in {"td", "th"}] for row in table.xpath(_ROWS)]
    if not rows or any(len(row) != 2 for row in rows):
        return None
    numbers = [number for row in rows for number in "".join(row[0].itertext()).split()]
    if any("".join(row[0].itertext()).strip() and not re.fullmatch(r"[\d\s]+", "".join(row[0].itertext()))
           for row in rows):
        return None
    if numbers and any(int(b) != int(a) + 1 for a, b in zip(numbers, numbers[1:]) if len(a + b) < 18):
        return None
    blocks = [block for row in rows for block in row[1].iter("pre")]
    around = (table, *list(table.iterancestors())[:3], *(cell for row in rows[:3] for cell in row))
    named = any(_CODE_NAME.search(node.get("class", "")) for node in around)
    if not (blocks or named) or not (numbers or named and any(row[0].get("data-line-number") for row in rows)):
        return None
    if len(rows) == 1 and len(blocks) == 1:
        return _fenced(_code_text(blocks[0]), _language(blocks[0]))
    lines = [_code_text(row[1]).rstrip("\n") for row in rows]
    return _fenced("\n".join(lines), _language(blocks[0] if blocks else rows[0][1]))


# -- pictures -------------------------------------------------------------------

# A picture waits beside its <img> as a processing instruction. Nothing that weighs or compares text sees one, so the
# choice of text is the same with and without pictures. The name is new in every process: no page can write it.
_PICTURE = "picture-" + secrets.token_hex(8)
_NO_TEXT = frozenset(("script", "style", "noscript", "template", "button"))
_PICTURELESS = ("pre", "code", "sup", "sub", "svg", "math")
_LABEL_MARKS = re.compile(r"[\\\[\]]")


def _has_text(node) -> bool:
    walk = etree.iterwalk(node, events=("start", "end"))
    for event, item in walk:
        skipped = item.tag in _NO_TEXT or not isinstance(item.tag, str)
        if event == "start" and skipped:
            walk.skip_subtree()
        elif event == "start" and item.text and item.text.strip():
            return True
        elif event == "end" and item is not node and item.tail and item.tail.strip():
            return True
    return False


def mark_picture(image, address: str | None, label: str) -> None:
    """Have `image` written as a picture at its place. Without an `address` its label stands for it wherever the page
    would have shown the picture in its text."""
    levels = 1      # up to the box whose text it belongs to: it goes when that text goes
    if address:
        for box in image.iterancestors():
            if _has_text(box):
                break
            levels += 1
    note = json.dumps([address, label, levels]).replace(">", "\\u003e")
    image.addprevious(etree.ProcessingInstruction(_PICTURE, note))


# -- what the walk does not write by itself --------------------------------------

_MATH_NODES = ('.//script[starts-with(translate(@type,"MATH/TEX","math/tex"),"math/tex")]'
               '|.//*[local-name()="math"]|.//*[@data-tex and string-length(@data-tex)>0]')
_PRE_WITH_MATH = './/pre[.//sup or .//sub or .//*[local-name()="math"]]'


@dataclass(frozen=True, slots=True)
class RenderOptions:
    """How one kind of page is written. The defaults are those of an ordinary page."""
    style: Literal["authored", "source", "springer"] = "authored"
    tables: Literal["simple", "spans", "html", "source"] = "simple"
    document_url: str = ""
    clause_lists: bool = False
    recovered_tables: bool = False
    declared_body: bool = False   # publisher-marked body, restricted parts already cut: its tables may stay HTML
    prose_marks: tuple = ()
    semantic_inline_html: bool = False
    transcript_inline_boundaries: bool = False
    escape_literal_link_labels: bool = False
    federal_register_prose: bool = False
    autolinks: bool = False
    inline_images: tuple[str, ...] = ("td", "p")


@dataclass(slots=True)
class Rendered:
    markdown: str
    warnings: list[str] = field(default_factory=list)
    math_count: int = 0
    code_count: int = 0
    inline_code_count: int = 0
    math_pre_count: int = 0
    tables: int = 0              # kept as HTML
    complex_tables: int = 0      # of which with merged cells


def _replace_with_text(node, value: str) -> None:
    """Put literal text where an element stood, for subtrees that are kept as HTML."""
    parent, previous = node.getparent(), node.getprevious()
    value += node.tail or ""
    if previous is not None:
        previous.tail = (previous.tail or "") + value
    else:
        parent.text = (parent.text or "") + value
    parent.remove(node)


class _Page:
    """The finished Markdown of single elements, found before the walk that writes the rest."""

    def __init__(self, content, options: RenderOptions):
        from ._html_markdown import MarkdownWriter    # a server that only searches never needs it

        self.content, self.options = content, options
        self.authored = options.style == "authored"
        self.atoms: dict = {}
        self.pictures: set = set()
        self.result = Rendered("")
        self.writer = MarkdownWriter(
            style=options.style, atoms=self.atoms, document_url=options.document_url,
            clause_anchors=self.authored and options.clause_lists, autolinks=options.autolinks,
            inline_images=options.inline_images, semantic_inline_html=options.semantic_inline_html,
            transcript_inline_boundaries=options.transcript_inline_boundaries,
            escape_literal_link_labels=options.escape_literal_link_labels,
            federal_register_prose=options.federal_register_prose, protect_tex=True,
        )

    def render(self) -> Rendered:
        content, result = self.content, self.result
        citable = {}
        for table in content.iter("table"):
            if mark := table.attrib.pop(_CITABLE, None):
                citable[table] = mark
        self._place_pictures()
        self.literal_lists = self._literal_lists()
        self._numbered_code_tables()    # before their <pre> and <code> parts are written on their own
        self._prose_marks()
        self._math_blocks()
        self._inline_code()
        self._math()
        for node in list(content.xpath(".//script|.//iframe")):
            if node not in self.atoms:      # a formula script already has its text
                _drop(node)
        self._code_blocks()
        self._scripts()
        self._tables(citable)
        for node in self.literal_lists:
            if self._inside(node):
                self._pictures_as_html(node)
                self.atoms[node] = "\n\n" + _recovered_html(node) + "\n\n"
        result.markdown = self.writer.convert(content).strip()
        result.math_count += self.writer.math_count
        return result

    def _place_pictures(self):
        for mark in list(self.content.iter(etree.ProcessingInstruction)):
            if mark.target != _PICTURE:
                continue
            address, label, levels = json.loads(mark.text)
            image, box = mark.getnext(), mark
            shown = image is not None and image.tag == "img" and not mark.tail
            if shown:
                _drop(image)
            for _ in range(levels):
                box = box.getparent() if box is not self.content else box
            wanted = _has_text(box) if address else shown and label
            if wanted and next(mark.iterancestors(*_PICTURELESS), None) is None:
                picture = lxml_html.Element("span", src=address or "", alt=label)
                picture.tail, mark.tail = mark.tail, None
                mark.getparent().replace(mark, picture)
                self.pictures.add(picture)
                self.atoms[picture] = "![%s](%s)" % (
                    _LABEL_MARKS.sub(r"\\\g<0>", label), address.replace("(", "%28").replace(")", "%29"),
                ) if address else self.writer.escape(label)
            else:
                _replace_with_text(mark, "")

    def _pictures_as_html(self, node):
        """For a part that is kept as HTML."""
        for picture in [item for item in node.iter("span") if item in self.pictures]:
            del self.atoms[picture]
            self.pictures.remove(picture)
            if picture.get("src"):
                picture.tag = "img"
            else:
                picture.text = picture.get("alt")

    def _inside(self, node) -> bool:
        """Still part of the tree and not within something that is already written."""
        for parent in node.iterancestors():
            if parent in self.atoms:
                return False
            if parent is self.content:
                return True
        return False

    def _listed(self, node) -> bool:
        return bool(self.literal_lists) and any(parent in self.literal_lists for parent in node.iterancestors())

    def _literal_lists(self) -> dict:
        # CommonMark counts consecutive list items. It cannot encode li[value], reverse order or nondecimal
        # markers. Keep the outer list as sanitized source HTML instead of guessing the displayed numbers.
        if self.options.clause_lists:
            return dict.fromkeys(self.content.xpath(".//ol[not(ancestor::ol or ancestor::ul)]"))
        found: dict = {}
        if self.options.tables == "simple" and self.content.find(".//ol") is not None:
            for ordered in self.content.xpath(".//ol[@start or @reversed or @type or li[@value]]"):
                outer = ordered
                for parent in ordered.iterancestors("ol", "ul"):
                    outer = parent
                if not outer.xpath("ancestor::pre|ancestor::code|ancestor::table"):
                    found[outer] = None
        return found

    def _numbered_code_tables(self):
        if not self.authored:
            return
        for table in self.content.xpath(".//table"):
            if self._inside(table) and not self._listed(table) and (code := _numbered_code(table)) is not None:
                self.atoms[table] = code
                self.result.code_count += 1

    def _prose_marks(self):
        from html import escape

        for node in self.options.prose_marks:
            if not self._inside(node):
                continue
            tag = "strong" if node.tag in {"strong", "b"} else "em"
            text = re.sub(r"[ \t\r\n\f]+", " ", node.text)
            self.atoms[node] = f"<{tag}>{escape(text, quote=False)}</{tag}>"

    def _math_blocks(self):
        """A preformatted block with mathematical markup is not literal code: keep its whole structure."""
        for node in self.content.xpath(_PRE_WITH_MATH):
            if not self._inside(node) or self._listed(node):
                continue    # a literal list keeps safe semantic tags itself
            self.result.math_count += len(node.xpath('.//sup|.//sub|.//*[local-name()="math"]'))
            semantic = copy.deepcopy(node)
            for script in list(semantic.xpath(".//script")):
                if script.get("type", "").lower().startswith("math/tex"):
                    # Keep explicit source TeX inert inside the retained HTML.
                    literal = lxml_html.Element("code")
                    literal.set("data-source-math-format", script.get("type"))
                    literal.text, literal.tail = script.text or "", script.tail
                    script.getparent().replace(script, literal)
                    self.result.math_count += 1
                else:
                    _drop(script)
            for active in list(semantic.xpath(".//iframe|.//object|.//embed|.//style|.//input|.//button")):
                _drop(active)
            for element in semantic.iter():
                for attribute in list(element.attrib):
                    lower = attribute.lower()
                    if lower.startswith("on") or lower in {"style", "srcdoc"}:
                        del element.attrib[attribute]
                    elif lower in {"href", "src", "xlink:href"}:
                        # Source literals remain relative where written. Only active schemes are removed.
                        value = re.sub(r"[\x00-\x20\x7f]", "", element.get(attribute)).lower()
                        if value.startswith(("javascript:", "vbscript:", "data:")):
                            del element.attrib[attribute]
            source = etree.tostring(semantic, encoding="unicode", with_tail=False)
            fence = "`" * max(3, max((len(run) + 1 for run in _BACKTICKS.findall(source)), default=3))
            self.atoms[node] = ("\n\n[수식 표기를 포함한 원문 서식 블록 — HTML 구조 보존]\n"
                                + fence + "html\n" + source + "\n" + fence + "\n\n")
            self.result.math_pre_count += 1
            self.result.warnings.append("pre 안의 위첨자·아래첨자·수식 태그를 원문 HTML 구조로 보존했습니다. 실행 코드 여부와 수식 의미는 확인하지 않았습니다.")

    def _inline_code(self):
        # Inline code is source text: keep literal backticks with a longer delimiter and no escaping.
        keep_in_tables = self.options.tables != "spans"
        for node in self.content.xpath(".//code[not(ancestor::pre)]"):
            if (not self._inside(node) or self._listed(node) or node.get("data-tex")
                    or node.xpath('.//sup|.//sub|.//*[local-name()="math"]|ancestor::*[local-name()="math"]')):
                continue
            if any(keep_in_tables or table.xpath(".//*[@rowspan or @colspan]")
                   for table in node.iterancestors("table")):
                continue    # tables written as HTML or by the walk keep their <code>
            text = node.text_content().replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
            if not text:
                self.atoms[node] = ""
                continue
            fence = "`" * max(1, max((len(run) + 1 for run in _BACKTICKS.findall(text)), default=1))
            pad = " " if (text.startswith("`") or text.endswith("`")
                          or (text.startswith(" ") and text.endswith(" ") and text.strip())) else ""
            self.atoms[node] = fence + pad + text + pad + fence
            self.result.inline_code_count += 1

    def _math(self):
        for node in self.content.xpath(_MATH_NODES):
            if not self._inside(node) or node in self.atoms:
                continue
            self.result.math_count += 1
            mathml = None
            if node.get("data-tex"):
                value = "\\(" + node.get("data-tex") + "\\)"
            elif node.tag == "script":
                tex = node.text or ""
                value = "$$\n" + tex + "\n$$" if "mode=display" in node.get("type", "") else "\\(" + tex + "\\)"
            else:
                annotations = node.xpath('.//*[local-name()="annotation" and contains(@encoding,"tex")]')
                if annotations:
                    value = "\\(" + "".join(annotations[0].itertext()) + "\\)"
                else:
                    mathml = etree.tostring(node, encoding="unicode", with_tail=False)
                    value = "\n\n[MathML 원문 — 수식 의미와 렌더링 확인 필요]\n```xml\n" + mathml + "\n```\n\n"
                    self.result.warnings.append("MathML은 원문 XML로 보존했습니다. 수식 렌더링과 의미는 직접 확인해야 합니다.")
                katex = _first(node.xpath("ancestor::*[" + _classes("katex") + "][1]"))
                if katex is not None and katex is not self.content:
                    node = katex
            if self._listed(node):
                # Restored inside raw list HTML, source math must remain inert.
                if mathml is None:
                    _replace_with_text(node, value)
                    continue
                code = lxml_html.Element("code")
                code.text, code.tail = mathml, node.tail
                node.getparent().replace(node, code)
                continue
            self.atoms[node] = value

    def _code_blocks(self):
        for node in self.content.xpath(".//pre"):
            if not self._inside(node) or node in self.atoms:
                continue
            code = _code_text(node) if self.authored else node.text_content()
            if self._listed(node):
                self.result.code_count += 1    # the literal block stays within its clause
            elif not code.strip():
                self.atoms[node] = ""
            else:
                self.atoms[node] = _fenced(code, _language(node) if self.authored else "")
                self.result.code_count += 1

    def _scripts(self):
        # Grouping carries meaning: A<sup>-1</sup> is an inverse, not A-1.
        for node in self.content.xpath(".//sup|.//sub"):
            if not self._inside(node) or node in self.atoms:
                continue
            semantic = copy.deepcopy(node)
            for element in semantic.iter():
                if isinstance(element.tag, str):
                    for attribute in list(element.attrib):
                        if element.tag != "a" or attribute not in {"href", "title"}:
                            del element.attrib[attribute]
            self.atoms[node] = etree.tostring(semantic, encoding="unicode", with_tail=False)
            self.result.math_count += 1

    def _tables(self, citable):
        mode = self.options.tables
        for table in self.content.xpath(".//table"):
            if not self._inside(table) or self._listed(table) or table in self.atoms:
                continue
            if mode == "simple":
                self._ordinary_table(table, citable.get(table))
            elif mode != "spans" or table.xpath(".//*[@rowspan or @colspan]"):
                self._source_table(table)

    def _ordinary_table(self, table, mark):
        """A pipe table when that loses nothing, else clean source HTML for public tables, else text."""
        if table.find(".//table") is not None:
            return    # the walk writes the cells of nested tables as lines
        written = [node for node in table.iterdescendants()
                   if node in self.atoms and node not in self.pictures and node.tag not in {"sup", "sub"}]
        citable = self.options.declared_body or mark == _fingerprint(table) and not written
        if not _simple_markdown_table(table) and citable:
            self._pictures_as_html(table)
            for node in written:    # formulas and code read as their own text inside the HTML
                _replace_with_text(node, self.atoms.pop(node).strip("`\n"))
            if self.options.recovered_tables:
                markup = _exported_table_html(table)
            else:
                markup = labelled_table_html(table) if _labelled(table) else _plain_table_html(table)
            self._keep_html(table, "\n\n" + markup + "\n\n", markup)
            return
        self.atoms[table] = "\n\n" + _pipe_table(table, self.writer) + "\n\n"

    def _source_table(self, table):
        """The adapters' tables: clickable HTML, or fenced HTML where the page must not render it."""
        render = self.options.tables == "html"
        self._pictures_as_html(table)
        written = [node for node in table.iterdescendants() if node in self.atoms]
        for node in written:
            if node.tag in {"sup", "sub"}:
                for element in node.iter():
                    for attribute in list(element.attrib):
                        if element.tag != "a" or attribute not in {"href", "title"}:
                            del element.attrib[attribute]
            elif table in node.iterancestors():
                render = False
                _replace_with_text(node, self.atoms.pop(node))
        for element in table.iter():
            for attribute in list(element.attrib):
                if attribute.lower().startswith("on") or attribute.lower() == "srcdoc":
                    del element.attrib[attribute]
        if render:
            # Drop active markup before returning clickable tables.
            for active in list(table.xpath(".//style|.//object|.//embed|.//form|.//svg|.//template|.//link"
                                           "|.//audio|.//video|.//source|.//track|.//picture")):
                _drop(active)
            _strip_attributes(table, False)
            markup = _serialized(table)
            self._keep_html(table, "\n\n" + markup + "\n\n", markup)
            return
        markup = etree.tostring(table, encoding="unicode", with_tail=False)
        value = "\n\n[병합 셀이 있는 원문 표 — 행·열 관계 확인 필요]\n```html\n" + markup + "\n```\n\n"
        self._keep_html(table, value, markup)

    def _keep_html(self, table, value: str, markup: str):
        self.atoms[table] = value
        self.result.tables += 1
        self.result.complex_tables += re.search(r"\s(?:rowspan|colspan)=", markup) is not None
        self.result.warnings.append(
            "표의 줄·열 및 병합 구조를 유지하기 위해 원문 HTML로 보존했습니다. 시각적 배열은 검토하지 않았습니다."
            if self.options.tables != "spans" else
            "rowspan/colspan 병합 표는 잘못된 Markdown 열로 변환하지 않고 원문 HTML로 보존했습니다.")


def render_markdown(content, options: RenderOptions) -> Rendered:
    """Write `content` (changed in the process) as Markdown. Code, math and tables stay where they stand."""
    return _Page(content, options).render()
