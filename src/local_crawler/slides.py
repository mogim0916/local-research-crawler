"""Slides: PresentationML (`.pptx`, `.pptm`) and OpenDocument presentations (`.odp`).

Written from ECMA-376 (parts PresentationML and DrawingML) and OpenDocument 1.3. One section per shown slide, in the
order of the presentation: title, shapes in reading order, speaker notes. Macros and media are never looked at.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache

from ._office_text import (
    SYMBOL_FONTS, Flow, Links, finish, number_text, raised, symbol_text, web_address,
)
from .document_base import MAX_DOCUMENT_PAGES, DocumentParseError
from .odf_text import OdfReader, name_of, q
from .xml_package import Package, bounded

MAX_GROUPS = 40             # groups in groups; every level is ordered on its own
MAX_POINTS = 100_000        # cells of all chart tables and nodes of all diagrams
_SCHEMA = "http://schemas.openxmlformats.org/"
_NS = {
    "p": _SCHEMA + "presentationml/2006/main", "a": _SCHEMA + "drawingml/2006/main",
    "r": _SCHEMA + "officeDocument/2006/relationships", "c": _SCHEMA + "drawingml/2006/chart",
    "dgm": _SCHEMA + "drawingml/2006/diagram", "mc": _SCHEMA + "markup-compatibility/2006",
    "m": _SCHEMA + "officeDocument/2006/math",
    "cp": _SCHEMA + "package/2006/metadata/core-properties", "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/", "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
    "cx": "http://schemas.microsoft.com/office/drawing/2014/chartex"}
_PREFIXES = {uri: prefix for prefix, uri in _NS.items()}
_FURNITURE = frozenset(("dt", "ftr", "sldNum", "hdr"))
Box = tuple[float, float, float, float]       # left, top, right, bottom


@lru_cache(maxsize=4096)
def _n(name: str) -> str:
    prefix, _, local = name.partition(":")
    return f"{{{_NS[prefix]}}}{local}"


@lru_cache(maxsize=4096)
def _short(tag: str) -> str:
    uri, _, name = tag[1:].partition("}")
    return f"{_PREFIXES.get(uri, '?')}:{name}"


@lru_cache(maxsize=1024)
def _path(path: str) -> str:
    return "/".join(_n(name) for name in path.split("/"))


def _find(node, path: str):
    """`node.find` for a path of short names; None in, None out."""
    return None if node is None else node.find(_path(path))


def _integer(value: str | None, default: int = 0) -> int:
    return int(value) if value and re.fullmatch(r"-?[0-9]{1,15}", value) else default


# -- reading order -----------------------------------------------------------------

def reading_order(boxes: list[Box | None]) -> list[int]:
    """The order in which a person reads boxes: rows from the top, in a row columns from the left.

    The slide is cut at the gaps that go through it, across first, then down, and again inside every part. What no
    gap divides is read by its top left corner. Boxes without a place keep their own order at the end.
    """
    def cut(items: list[int], axis: int, depth: int, tried: bool = False) -> list[int]:
        if len(items) < 2 or depth > 40:
            return sorted(items, key=lambda i: (boxes[i][1], boxes[i][0], i))
        items = sorted(items, key=lambda i: (boxes[i][axis], i))
        parts, end = [[items[0]]], boxes[items[0]][axis + 2]
        for i in items[1:]:
            low, high = boxes[i][axis], boxes[i][axis + 2]
            # Frames are larger than their text and may overlap a little.
            slack = 0.2 * min(high - low, end - boxes[parts[-1][-1]][axis])
            if low >= end - max(0.0, slack):
                parts.append([i])
                end = high
            else:
                parts[-1].append(i)
                end = max(end, high)
        if len(parts) == 1 and tried:
            return sorted(items, key=lambda i: (boxes[i][1], boxes[i][0], i))
        return [i for part in parts for i in cut(part, 1 - axis, depth + 1, len(parts) == 1)]

    placed = [i for i, box in enumerate(boxes) if box is not None]
    if len(placed) > 2000:
        placed.sort(key=lambda i: (boxes[i][1], boxes[i][0], i))
    else:
        placed = cut(placed, 1, 0)
    return placed + [i for i, box in enumerate(boxes) if box is None]


def _slide_heading(number: int, title: str) -> str:
    title = " ".join(title.split())
    return f"Slide {number}: {title}" if title else f"Slide {number}"


def _write_slide(flow: Flow, number: int, title: str, shapes: list[tuple[Box | None, Flow]], notes: Flow) -> None:
    flow.heading(2, _slide_heading(number, title))
    shapes = [shape for shape in shapes if shape[1].blocks]
    for i in reading_order([box for box, _ in shapes]):
        flow.extend(shapes[i][1])
    if notes.blocks:
        flow.para("Notes:")
        flow.extend(notes)


# -- PresentationML ------------------------------------------------------------------

_AUTO_KINDS = (("arabicDb", "wide"), ("arabic", "decimal"), ("alphaLc", "lower"), ("alphaUc", "upper"),
               ("romanLc", "roman"), ("romanUc", "ROMAN"), ("circleNumWdBlack", "black_circled"),
               ("circleNum", "circled"), ("ea1", "chinese"))


def _auto_number(number: int, kind: str) -> str:
    text = number_text(number, next((name for start, name in _AUTO_KINDS if kind.startswith(start)), "decimal"))
    if kind.endswith("ParenBoth"):
        return f"({text})"
    return text + (")" if kind.endswith("ParenR") else "." if kind.endswith("Period") else "")


class _Shown:
    """Stored chart numbers as their format shows them, as far as the format is a simple one."""

    def __init__(self, date1904: bool):
        self.origin = date(1904, 1, 1) if date1904 else date(1899, 12, 30)
        self.unsure = False

    def text(self, value: str, code: str) -> str:
        value, code = value.strip(), re.sub(r'\\(.)|"([^"]*)"|_.|\*.|\[[^\]]*\]', r"\1\2", code.split(";")[0]).strip()
        if not value or code in {"", "General", "@"}:
            return value
        try:
            number = Decimal(value)
        except InvalidOperation:
            return value
        if not number.is_finite() or abs(number) > Decimal(10) ** 15:
            return value
        if match := re.fullmatch(r"(#,##0|0|#)(?:\.(0{1,12}))?(%?)", code):
            places = Decimal(1).scaleb(-len(match[2] or ""))
            number = (number * 100 if match[3] else number).quantize(places, ROUND_HALF_UP)
            return f"{number:{',' if ',' in match[1] else ''}f}{match[3]}"
        if re.search(r"y", code, re.I) and 0 < number < 2_900_000:
            day = self.origin + timedelta(days=int(number))
            forms = {"yyyy": f"{day.year:04}", "yy": f"{day.year % 100:02}", "mm": f"{day.month:02}",
                     "m": str(day.month), "dd": f"{day.day:02}", "d": str(day.day)}
            tokens = re.findall(r"[A-Za-z]+|[^A-Za-z]+", code)
            if all(token.lower() in forms or not token.isascii() or not token.isalpha() for token in tokens):
                return "".join(forms.get(token.lower(), token) for token in tokens)
            self.unsure = True
            return day.isoformat()
        self.unsure = True
        return value


class _Pptx:
    def __init__(self, content: bytes):
        self.package = Package(content, "pptx")
        self.links, self.omitted, self.warnings = Links(), Counter(), []
        self.parts: dict[str, tuple] = {}       # layouts and masters: root and relationships
        self.drawn: dict[str, Flow] = {}        # charts and diagrams by their part
        self.inherited: dict[tuple, list] = {}  # what a placeholder of a layout takes from there and from the master
        self.bullets: dict[tuple, object] = {}
        self.points = 0
        self.unsure_numbers = False

    def _shared(self, part: str) -> tuple:
        if part not in self.parts:
            self.parts[part] = self.package.xml(part), self.package.relations(part)
        return self.parts[part]

    def read(self) -> dict:
        root_relations = self.package.relations("")
        main = root_relations.of("officeDocument", "ppt/presentation.xml")
        self.presentation = self.package.xml(main)
        if self.presentation is None or _short(self.presentation.tag) != "p:presentation":
            raise self.package.damaged("the package has no presentation part.")
        relations = self.package.relations(main)
        size = _find(self.presentation, "p:sldSz")
        self.size = (_integer(size.get("cx")), _integer(size.get("cy"))) if size is not None else (0, 0)
        flow, seen, first_title = Flow(), set(), ""
        entries = self.presentation.findall(f"{_n('p:sldIdLst')}/{_n('p:sldId')}")
        if len(entries) > MAX_DOCUMENT_PAGES:
            raise self.package.limit("too many slides.")
        for number, entry in enumerate(entries, 1):
            part = relations[entry.get(_n("r:id"))].target
            slide = None if part in seen else self.package.xml(part)
            seen.add(part)
            if slide is None:
                self.omitted["missing_slide"] += 1
            elif slide.get("show") in {"0", "false"}:
                self.omitted["hidden_slide"] += 1
            else:
                title = self._slide(slide, part, number, flow)
                first_title = first_title or title
        properties = self.package.xml(root_relations.of("core-properties", "docProps/core.xml"))

        def value(name: str) -> str:
            node = _find(properties, name)
            return "" if node is None else node.text or ""

        if self.unsure_numbers:
            self.warnings.append("Some chart numbers are given as stored, because their display format is not simple.")
        return finish(flow, "pptx", links=self.links, omitted=self.omitted, warnings=self.warnings,
                      title=value("dc:title"), heading=first_title, authors=[value("dc:creator")],
                      created=value("dcterms:created"), modified=value("dcterms:modified"), slide_count=len(entries))

    # -- a slide -------------------------------------------------------------------

    def _slide(self, slide, part: str, number: int, flow: Flow) -> str:
        self.relations_here = self.package.relations(part)
        self.layout, layout_relations = self._shared(self.relations_here.of("slideLayout"))
        self.master = self._shared(layout_relations.of("slideMaster"))[0]
        self.layout_name = self.relations_here.of("slideLayout")
        titles, shapes = [], []
        self._tree(_find(slide, "p:cSld/p:spTree"), shapes, titles)
        title = " ".join(titles)
        notes = Flow()
        if notes_part := self.relations_here.of("notesSlide"):
            root, slide_relations = self.package.xml(notes_part), self.relations_here
            self.relations_here = self.package.relations(notes_part)
            for shape in () if root is None else root.iter(_n("p:sp")):
                place = _find(shape, "p:nvSpPr/p:nvPr/p:ph")
                if place is not None and place.get("type") == "body":
                    self._text(_find(shape, "p:txBody"), notes, None)
            self.relations_here = slide_relations
        if comments := self.relations_here.of("comments"):
            root = self.package.xml(comments)
            self.omitted["comment"] += 0 if root is None else sum(1 for node in root if _short(node.tag)[-3:] == ":cm")
        _write_slide(flow, number, title, shapes, notes)
        return title

    def _tree(self, tree, shapes: list, titles: list[str], depth: int = 0) -> None:
        """Collect (box, content) of every shape; titles go to their own list."""
        if depth > MAX_GROUPS:
            raise self.package.limit("groups are nested too deeply.")
        for node in () if tree is None else tree:
            name = _short(node.tag)
            if name == "mc:AlternateContent":
                choices = [choice for choice in node if _short(choice.tag) in {"mc:Choice", "mc:Fallback"}]
                known = next((choice for choice in choices if any(
                    _short(child.tag) in {"p:sp", "p:grpSp", "p:graphicFrame", "p:pic"} for child in choice)), None)
                self._tree(known, shapes, titles, depth)
                continue
            if name == "p:contentPart":
                self.omitted["ink"] += 1
            if name not in {"p:sp", "p:grpSp", "p:graphicFrame", "p:pic"}:
                continue
            facts = _find(node[0], "p:cNvPr") if len(node) else None
            if facts is not None and facts.get("hidden") in {"1", "true"}:
                self.omitted["hidden_shape"] += 1
                continue
            place = _find(node, "p:nvSpPr/p:nvPr/p:ph")
            kind = place.get("type", "obj") if place is not None else ""
            if kind in _FURNITURE:
                continue
            chain = self._inherited(place) if place is not None else []
            box = self._box(node, chain)
            if not depth and box and all(self.size) and (box[2] < 0 or box[3] < 0 or box[0] > self.size[0]
                                                   or box[1] > self.size[1]):
                self.omitted["off_slide_shape"] += any(text.text for text in node.iter(_n("a:t")))
                continue
            content = Flow()
            if name == "p:grpSp":
                inner: list = []
                self._tree(node, inner, titles, depth + 1)
                inner = [shape for shape in inner if shape[1].blocks]
                for i in reading_order([place for place, _ in inner]):
                    content.extend(inner[i][1])
            elif name == "p:graphicFrame":
                self._graphic(_find(node, "a:graphic/a:graphicData"), content)
            elif name == "p:pic":
                media = _find(node, "p:nvPicPr/p:nvPr")
                moving = media is not None and any("video" in child.tag.lower() or "audio" in child.tag.lower()
                                                   for child in media)
                self.omitted["media" if moving else "image"] += 1
            elif kind in {"title", "ctrTitle"}:
                self._text(_find(node, "p:txBody"), content, None)
                if text := " ".join(content.text().split()):
                    titles.append(text)
                continue
            else:
                self._text(_find(node, "p:txBody"), content, (kind, place, chain))
            shapes.append((box, content))

    def _inherited(self, place) -> list:
        """The placeholders of the layout and of the master that this one takes its settings from."""
        kind, index = place.get("type", "obj"), place.get("idx", "0")
        key = self.layout_name, kind, index
        if key in self.inherited:
            return self.inherited[key]
        found = self.inherited[key] = []
        for root in (self.layout, self.master):
            rows = [] if root is None else [
                (shape, mark) for shape in root.iterfind(f"{_n('p:cSld')}/{_n('p:spTree')}/{_n('p:sp')}")
                if (mark := _find(shape, "p:nvSpPr/p:nvPr/p:ph")) is not None]
            if root is self.layout:
                match = next((row for row in rows if row[1].get("idx", "0") == index), None) or next(
                    (row for row in rows if row[1].get("type", "obj") == kind), None)
                if match:
                    kind = match[1].get("type", "obj") if kind == "obj" else kind
            else:
                wanted = "title" if kind in {"title", "ctrTitle"} else "body"
                match = next((row for row in rows if row[1].get("type", "obj") == wanted), None)
            if match:
                found.append(match[0])
        return found

    @staticmethod
    def _box(node, chain: list) -> Box | None:
        for shape in (node, *chain):
            for path in ("p:spPr/a:xfrm", "p:grpSpPr/a:xfrm", "p:xfrm"):
                offset, extent = _find(shape, path + "/a:off"), _find(shape, path + "/a:ext")
                if offset is not None and extent is not None:
                    left, top = _integer(offset.get("x")), _integer(offset.get("y"))
                    return left, top, left + _integer(extent.get("cx")), top + _integer(extent.get("cy"))
        return None

    # -- text ----------------------------------------------------------------------

    def _bullet(self, properties, level: int, body, role: tuple | None):
        """The element that decides on the bullet of a paragraph: its own, or the nearest inherited one."""
        def own(node):
            return None if node is None else next(
                (child for child in node if _short(child.tag) in {"a:buNone", "a:buChar", "a:buAutoNum", "a:buBlip"}), None)

        if role is None:
            return None
        found, wanted = own(properties), f"a:lvl{level + 1}pPr"
        if found is None:
            found = own(_find(body, "a:lstStyle/" + wanted))
        if found is not None:
            return found
        kind, place, chain = role
        key = (self.layout_name, kind, place.get("idx", "0") if place is not None else None, level)
        if key not in self.bullets:
            style = "p:bodyStyle" if place is not None else "p:otherStyle"
            for start, path in (*((shape, "p:txBody/a:lstStyle/") for shape in chain),
                                (self.master, f"p:txStyles/{style}/"),
                                *(((self.presentation, "p:defaultTextStyle/"),) if place is None else ())):
                found = own(_find(start, path + wanted))
                if found is not None:
                    break
            self.bullets[key] = found
        return self.bullets[key]

    def _text(self, body, flow: Flow, role: tuple | None) -> None:
        """Paragraphs with their levels as lists. Without a `role` (titles, notes, cells) levels are only text."""
        counts: dict[int, tuple[str, int, int]] = {}        # level -> kind of number, its start, last number
        flow.end_list()
        for paragraph in () if body is None else body.iterfind(_n("a:p")):
            text = self._runs(paragraph)
            if not text.strip():
                continue
            properties = _find(paragraph, "a:pPr")
            level = max(0, min(8, _integer(properties.get("lvl")))) if properties is not None else 0
            bullet = self._bullet(properties, level, body, role)
            for deeper in [key for key in counts if key > level]:
                del counts[deeper]
            kind = "" if bullet is None else _short(bullet.tag)
            if kind == "a:buAutoNum":
                number = bullet.get("type", ""), max(1, min(32767, _integer(bullet.get("startAt"), 1)))
                last = counts[level][2] + 1 if level in counts and counts[level][:2] == number else number[1]
                counts[level] = (*number, last)
                flow.item(level, _auto_number(last, number[0]), text)
                continue
            counts.pop(level, None)
            if kind in {"a:buChar", "a:buBlip"} or level and role is not None:
                flow.item(level, "-", text)
            else:
                flow.para(text)
        flow.end_list()

    def _runs(self, paragraph) -> str:
        runs: list[tuple[str, str]] = []
        for node in paragraph:
            name = _short(node.tag)
            if name in {"a:r", "a:fld"}:
                text, settings, url = "".join(part.text or "" for part in node.iterfind(_n("a:t"))), _find(node, "a:rPr"), ""
                if settings is not None:
                    symbol = _find(settings, "a:latin")
                    if symbol is None or symbol.get("typeface", "").lower() not in SYMBOL_FONTS:
                        # This font is only for the characters that the font of the text does not have.
                        symbol = _find(settings, "a:sym")
                        if not any("\uf020" <= char <= "\uf0ff" for char in text) and not (
                                len(text) == 1 and "\x80" <= text <= "\xff"):
                            symbol = None
                    if symbol is not None:
                        text, unknown = symbol_text(text, symbol.get("typeface", ""))
                        self.omitted["symbol"] += unknown
                    shift = _integer(settings.get("baseline", "").rstrip("%"))
                    text = raised(text, (shift > 0) - (shift < 0))
                    link = _find(settings, "a:hlinkClick")
                    if link is not None:
                        relation = self.relations_here[link.get(_n("r:id"))]
                        url = web_address(relation.target) if relation.kind == "hyperlink" else ""
                runs.append((text.replace("\v", "\n").replace("_x000B_", "\n"), url))
            elif name == "a:br":
                runs.append(("\n", ""))
            elif name in {"mc:AlternateContent", "a14:m", "m:oMath", "m:oMathPara"}:
                choice = _find(node, "mc:Choice") if name == "mc:AlternateContent" else node
                formula = "".join(part.text or "" for part in (() if choice is None else choice.iter(_n("m:t"))))
                self.omitted["equation"] += 1
                runs.append((formula, ""))
        return self.links.join(runs)

    # -- tables, charts, diagrams ----------------------------------------------------

    def _graphic(self, data, flow: Flow) -> None:
        child = None if data is None else next(iter(data), None)
        name = "" if child is None else _short(child.tag)
        if name == "a:tbl":
            self._table(child, flow)
        elif name == "c:chart":
            self._drawn(self.relations_here[child.get(_n("r:id"))].target, self._chart, "chart", flow)
        elif name == "dgm:relIds":
            self._drawn(self.relations_here[child.get(_n("r:dm"))].target, self._diagram, "diagram", flow)
        elif name == "cx:chart":
            self.omitted["chart"] += 1
        elif child is not None:
            self.omitted["object"] += 1

    def _drawn(self, part: str, draw: Callable, kind: str, flow: Flow) -> None:
        if part not in self.drawn:
            content, root = Flow(), self.package.xml(part)
            if root is not None:
                draw(root, content)
            self.drawn[part] = content
        self.omitted[kind] += not self.drawn[part].blocks
        flow.extend(self.drawn[part])

    def _table(self, table, flow: Flow) -> None:
        rows = []
        for row in table.iterfind(_n("a:tr")):
            cells = []
            for cell in row.iterfind(_n("a:tc")):
                if cell.get("hMerge") in {"1", "true"} or cell.get("vMerge") in {"1", "true"}:
                    continue
                content = Flow(inline=True)
                self._text(_find(cell, "a:txBody"), content, None)
                cells.append((content, _integer(cell.get("rowSpan"), 1), _integer(cell.get("gridSpan"), 1)))
            rows.append(cells)
        properties = _find(table, "a:tblPr")
        flow.table(rows, header=properties is not None and properties.get("firstRow") in {"1", "true"})

    def _count(self, points: int) -> None:
        self.points += points
        if self.points > MAX_POINTS:
            raise self.package.limit("charts and diagrams hold too many points.")

    def _cached(self, node, shown: _Shown) -> dict[int, str]:
        """The values that the file keeps for a reference: index -> text. Several levels of labels are joined."""
        found: dict[int, str] = {}
        if node is None:
            return found
        for cache in node.iter(_n("c:strCache"), _n("c:numCache"), _n("c:strLit"), _n("c:numLit"), _n("c:multiLvlStrCache")):
            code = _find(cache, "c:formatCode")
            levels = cache.findall(_n("c:lvl")) or [cache]
            for level in reversed(levels):          # the outermost level comes last in the file
                points = {_integer(point.get("idx")): point for point in level.iterfind(_n("c:pt"))}
                self._count(len(points))
                for index, point in points.items():
                    value = _find(point, "c:v")
                    text = "" if value is None else value.text or ""
                    if cache.tag in {_n("c:numCache"), _n("c:numLit")}:
                        text = shown.text(text, point.get("formatCode") or (code.text if code is not None else "") or "")
                    found[index] = f"{found[index]} / {text}" if found.get(index) else text
            break
        return found

    def _chart(self, root, flow: Flow) -> None:
        dates = _find(root, "c:date1904")
        shown = _Shown(dates is not None and dates.get("val", "1") in {"1", "true"})
        title = _find(root, "c:chart/c:title/c:tx")
        if title is not None:
            rich = _find(title, "c:rich")
            text = " ".join(self._runs(paragraph) for paragraph in rich.iterfind(_n("a:p"))) if rich is not None else \
                " ".join(self._cached(title, shown).values())
            flow.para(text)
        groups: list[tuple[dict[int, str], list[tuple[str, dict[int, str]]]]] = []
        for series in root.iter(_n("c:ser")):
            name = " ".join(self._cached(_find(series, "c:tx"), shown).values())
            literal = _find(series, "c:tx/c:v")
            name = name or (literal.text or "" if literal is not None else "")
            labels = self._cached(_find(series, "c:cat"), shown) or self._cached(_find(series, "c:xVal"), shown)
            columns = [(name, self._cached(_find(series, "c:val"), shown) or self._cached(_find(series, "c:yVal"), shown))]
            if sizes := self._cached(_find(series, "c:bubbleSize"), shown):
                columns.append((f"{name} (size)".strip(), sizes))
            if not columns[0][1]:
                self.omitted["chart_series"] += 1
                continue
            if groups and (groups[-1][0] == labels or not labels):
                groups[-1][1].extend(columns)
            else:
                groups.append((labels, columns))
        for labels, columns in groups:
            indexes = sorted(set(labels).union(*(values for _, values in columns)))
            self._count(len(indexes) * (len(columns) + 1))
            table = [["", *(name for name, _ in columns)]]
            table += [[labels.get(index, ""), *(values.get(index, "") for _, values in columns)] for index in indexes]
            rows = []
            for texts in table:
                rows.append([])
                for text in texts:
                    cell = Flow(inline=True)
                    cell.para(text)
                    rows[-1].append((cell, 1, 1))
            flow.table(rows, header=True)
        self.unsure_numbers = self.unsure_numbers or shown.unsure
        if not groups:
            flow.blocks = []        # a title alone is not the chart

    def _diagram(self, root, flow: Flow) -> None:
        """The text of a SmartArt drawing as the outline that its data model describes."""
        texts, children, starts, below = {}, {}, [], set()
        for point in root.iterfind(f"{_n('dgm:ptLst')}/{_n('dgm:pt')}"):
            kind, identity = point.get("type", "node"), point.get("modelId", "")
            if kind == "doc":
                starts.append(identity)
            if kind in {"node", "asst"}:
                body = _find(point, "dgm:t")
                texts[identity] = " ".join(filter(None, (self._runs(paragraph).strip() for paragraph in (
                    () if body is None else body.iterfind(_n("a:p"))))))
        self._count(len(texts))
        for link in root.iterfind(f"{_n('dgm:cxnLst')}/{_n('dgm:cxn')}"):
            if link.get("type", "parOf") == "parOf":
                children.setdefault(link.get("srcId", ""), []).append((_integer(link.get("srcOrd")), link.get("destId", "")))
                below.add(link.get("destId", ""))
        seen: set[str] = set()
        # Points that no chain from the document reaches are written all the same, in the order of the file.
        for start in (*starts, *(identity for identity in texts if identity not in below), *texts):
            waiting = [(start, 0 if start in texts else -1)]
            while waiting:
                identity, level = waiting.pop()
                if identity in seen:
                    continue
                seen.add(identity)
                if identity in texts:
                    flow.item(min(level, 20), "-", texts[identity])
                waiting += [(child, level + 1) for _, child in sorted(children.get(identity, ()), reverse=True)]


@bounded("pptx")
def parse_pptx(content: bytes) -> dict:
    """Read a PowerPoint presentation (`.pptx`, `.pptm`): one section for every slide that is shown."""
    return _Pptx(content).read()


# -- OpenDocument presentations ----------------------------------------------------------

_UNITS = {"cm": 1.0, "mm": 0.1, "in": 2.54, "pt": 2.54 / 72, "pc": 2.54 / 6, "px": 2.54 / 96}


def _length(value: str | None) -> float | None:
    match = re.fullmatch(r"(-?[0-9]{1,9}(?:\.[0-9]{1,9})?)(cm|mm|in|pt|pc|px)", (value or "").strip())
    return float(match[1]) * _UNITS[match[2]] if match else None


def _odp_box(node) -> Box | None:
    left, top = _length(node.get(q("svg:x"))), _length(node.get(q("svg:y")))
    if left is None or top is None:
        match = re.search(r"translate\s*\(\s*(\S+)\s+([^\s)]+)", node.get(q("draw:transform"), "")[:500])
        left, top = (_length(match[1]), _length(match[2])) if match else (None, None)
    if left is None or top is None:
        return _odp_box(node[0]) if name_of(node) == "draw:a" and len(node) else None
    return (left, top, left + (_length(node.get(q("svg:width"))) or 0.0), top + (_length(node.get(q("svg:height"))) or 0.0))


def _odp_shapes(reader: OdfReader, parent, titles: list[str], depth: int = 0) -> list[tuple[Box | None, Flow]]:
    if depth > MAX_GROUPS:
        raise reader.package.limit("groups are nested too deeply.")
    shapes = []
    for node in parent:
        role = node.get(q("presentation:class"), "")
        if (not name_of(node).startswith(("draw:", "office:annotation")) or role in {"header", "footer", "date-time", "page-number"}
                or node.get(q("presentation:placeholder")) == "true"):
            continue
        content, place = Flow(), _odp_box(node)
        if name_of(node) == "draw:g":
            inner = [shape for shape in _odp_shapes(reader, node, titles, depth + 1) if shape[1].blocks]
            if boxes := [box for box, _ in inner if box]:       # a group has no place of its own
                place = (min(box[0] for box in boxes), min(box[1] for box in boxes),
                         max(box[2] for box in boxes), max(box[3] for box in boxes))
            for i in reading_order([box for box, _ in inner]):
                content.extend(inner[i][1])
        else:
            reader.block(node, content)
        if role == "title":
            titles.extend(filter(None, [" ".join(content.text().split())]))
        else:
            shapes.append((place, content))
    return shapes


@bounded("odp")
def parse_odp(content: bytes) -> dict:
    """Read an OpenDocument presentation: one section for every slide that is shown."""
    reader, flow = OdfReader(Package(content, "odp")), Flow()
    body = reader.root.find(f"{q('office:body')}/{q('office:presentation')}")
    if body is None:
        raise DocumentParseError("odp_damaged: the document has no presentation part.", code="unsupported_format")
    pages = body.findall(q("draw:page"))
    if len(pages) > MAX_DOCUMENT_PAGES:
        raise reader.package.limit("too many slides.")
    first_title = ""
    for number, page in enumerate(pages, 1):
        if reader.style_value("drawing-page", page.get(q("draw:style-name")), "presentation:visibility") == "hidden":
            reader.omitted["hidden_slide"] += 1
            continue
        titles, notes = [], Flow()
        shapes = _odp_shapes(reader, page, titles)
        for part in page.findall(q("presentation:notes")):
            for frame in part.findall(q("draw:frame")):
                if frame.get(q("presentation:class")) == "notes":
                    reader.block(frame, notes)
        _write_slide(flow, number, " ".join(titles), shapes, notes)
        first_title = first_title or " ".join(titles)
    return finish(flow, "odp", notes=reader.notes, links=reader.links, omitted=reader.omitted, heading=first_title,
                  slide_count=len(pages), **reader.properties())


