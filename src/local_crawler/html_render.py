"""Write Markdown from a tree of our own choice, keeping code, math and tables where they stand."""

from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass
from html import escape
from typing import Literal

from lxml import etree, html as lxml_html

from .html_dom import (
    _BODY_HEADING, _DISCLOSURE_ATTRIBUTE, _RECOVERED_HTML_ATTRS, _RECOVERY_BLOCK_TAGS, _SPACE, _TABLE_ELEMENTS,
    _TEX, _classes, _drop, _first, _recovered_html, _suppress_ordinals, _text,
)
from .html_visibility import _body_chrome, _body_restricted, _body_visible

_SIMPLE_TABLE_INLINE = {
    "a", "abbr", "b", "cite", "code", "del", "em", "i", "img", "ins", "kbd", "mark",
    "q", "s", "samp", "small", "span", "strong", "time", "var",
}
_ADJ_LINK_OPEN = frozenset("([{\"'“‘「『〈《【")
_ADJ_LINK_CLOSE = frozenset(".,;:!?)]}\"'”’」』〉》】·|/—–-")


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


def _has_real_span(table) -> bool:
    """True if any cell directly belonging to table spans more than one row or column (or is invalid/0)."""
    for cell in table.xpath("./tr/*[@rowspan or @colspan]|./thead/tr/*[@rowspan or @colspan]"
                            "|./tbody/tr/*[@rowspan or @colspan]|./tfoot/tr/*[@rowspan or @colspan]"):
        for attr in ("rowspan", "colspan"):
            raw = cell.get(attr)
            if raw is None:
                continue
            val = raw.strip()
            if val != "1":
                return True
    return False


def _simple_markdown_table(table) -> bool:
    """True when table can be rendered as a faithful GFM pipe table without losing spans, scope or structure."""
    if (table.find("./caption") is not None or table.find(".//table") is not None
            or table.find(".//*[@scope]") is not None or table.find(".//*[@headers]") is not None
            or _has_real_span(table)):
        return False
    children = [child for child in table if isinstance(child.tag, str) and child.tag != "colgroup"]
    tags = [child.tag for child in children]
    if tags == ["thead", "tbody"]:
        head_rows = children[0].findall("tr")
        body_rows = children[1].findall("tr")
        if len(head_rows) != 1 or not body_rows:
            return False
    elif tags == ["tbody"] or (tags and all(tag == "tr" for tag in tags)):
        all_rows = children[0].findall("tr") if tags == ["tbody"] else children
        if len(all_rows) < 2:
            return False
        head_rows, body_rows = [all_rows[0]], all_rows[1:]
    else:
        return False
    head_cells = [cell for cell in head_rows[0] if isinstance(cell.tag, str)]
    if not head_cells or any(cell.tag != "th" for cell in head_cells):
        return False
    width = len(head_cells)
    for row in body_rows:
        cells = [cell for cell in row if isinstance(cell.tag, str)]
        if len(cells) != width or any(cell.tag != "td" for cell in cells):
            return False
    for row in (*head_rows, *body_rows):
        for cell in row:
            if not isinstance(cell.tag, str):
                continue
            if "LOCALCRAWLERPROTECTED" in (cell.text or ""):
                return False
            for desc in cell.iterdescendants():
                if not isinstance(desc.tag, str):
                    continue
                if desc.tag in {"div", "p"}:
                    # Allow a single inline-only badge/text wrapper directly inside a table cell.
                    if (desc.getparent() is cell and len(cell) == 1
                            and not (cell.text or "").strip() and not (desc.tail or "").strip()):
                        continue
                    return False
                if desc.tag not in _SIMPLE_TABLE_INLINE:
                    return False
                if desc.tag == "code" and desc.get("data-tex"):
                    return False
                if "LOCALCRAWLERPROTECTED" in (desc.text or "") or "LOCALCRAWLERPROTECTED" in (desc.tail or ""):
                    return False
    return True


def _unwrap_layout_tables(content) -> int:
    """Turn arrangement tables into plain blocks, so their text reads as text. Data tables stay."""
    chosen = [table for table in content.iter("table")
              if not table.xpath("ancestor::pre|ancestor::code") and _layout_table(table)]
    for table in chosen:
        for part in table.xpath("./tr|./tbody|./tbody/tr|./tfoot|./tfoot/tr|./tr/td|./tbody/tr/td|./tfoot/tr/td"):
            part.tag = "div"
            for name in ("rowspan", "colspan"):
                part.attrib.pop(name, None)
        for part in table.xpath("./colgroup|./col"):
            _drop(part)
        table.tag = "div"
    return len(chosen)


_TABLE_HTML_ATTRS = {"colspan", "rowspan", "scope", "headers", "href", "src", "alt", "id"}


def _plain_table_html(table) -> str:
    """The table's cells and spans without its styling."""
    for node in table.iter():
        if isinstance(node.tag, str):
            for name in set(node.attrib) - _TABLE_HTML_ATTRS:
                del node.attrib[name]
            if node.tag not in {"pre", "code"} and not any(
                    parent.tag in {"pre", "code"} for parent in node.iterancestors()):
                node.text = re.sub(r"\s*[\r\n]\s*", "\n", node.text) if node.text else node.text
                node.tail = re.sub(r"\s*[\r\n]\s*", "\n", node.tail) if node.tail and node is not table else node.tail
    return etree.tostring(table, encoding="unicode", with_tail=False)


def _protect_special_content(content, *, preserve_tables: bool = False, render_tables: bool = False,
                             inline_prose_marks=(), authored_tables: bool = False,
                             render_clause_lists: bool = False, recovered_tables: bool = False,
                             public_disclosures: bool = False, density_lists: bool = False):
    replacements: dict[str, tuple[str, str]] = {}
    warnings = []
    math_count = 0
    code_count = 0

    def token(value: str, kind: str) -> str:
        key = f"LOCALCRAWLERPROTECTED{len(replacements):06d}TOKEN"
        replacements[key] = (value, kind)
        return key

    def replace_node(node, value: str, kind: str):
        parent = node.getparent()
        lift_figure = (
            density_lists and kind in {"code", "math_pre"}
            and parent is not None and parent.tag == "figure" and parent.getparent() is not None
            and parent.find(".//img") is None
        )
        block_tag = "p" if (
            kind == "density_list"
            or lift_figure
            or (density_lists and kind in {"code", "math_pre", "table"}
                and parent is not None and parent.tag in _RECOVERY_BLOCK_TAGS)
            or (density_lists and kind == "inline_code"
                and parent is not None and parent.tag in {"div", "section", "article", "main"}
                and not (parent.text or "").strip() and not (node.tail or "").strip()
                and (node.getprevious() is None or node.getprevious().tag in _RECOVERY_BLOCK_TAGS | {"h1", "h2", "h3", "h4", "h5", "h6", "p"})
                and (node.getnext() is None or node.getnext().tag in _RECOVERY_BLOCK_TAGS | {"h1", "h2", "h3", "h4", "h5", "h6", "p"}))
        ) else "span"
        replacement = lxml_html.Element(block_tag)
        replacement.text = token(value, kind)
        if lift_figure:
            # Trafilatura discards <figure> when include_images=False; lift code out of image-free figures.
            fig_parent = parent.getparent()
            replacement.tail = parent.tail
            parent.tail = None
            fig_parent.insert(fig_parent.index(parent) + 1, replacement)
            parent.remove(node)
            if not _text(parent) and not len(parent):
                fig_parent.remove(parent)
            return
        replacement.tail = node.tail
        parent.replace(node, replacement)

    # CommonMark counts consecutive list items. It cannot encode li[value],
    # reverse order or nondecimal markers. Keep the outer list as sanitized
    # source HTML instead of computing or guessing the displayed ordinals.
    literal_lists = {}
    if render_clause_lists:
        literal_lists = dict.fromkeys(content.xpath(".//ol[not(ancestor::ol or ancestor::ul)]"))
    elif (authored_tables or density_lists) and content.find(".//ol") is not None:
        for ordered in content.xpath(".//ol[@start or @reversed or @type or li[@value]]"):
            outer = ordered
            for parent in ordered.iterancestors("ol", "ul"):
                outer = parent
            if density_lists and (
                not _body_visible(outer, include_public_details=True)
                or not outer.xpath("./li[.//text()[normalize-space() and not(ancestor::a)]]")
                or any((child.tag != "script" and _body_chrome(child)) or _body_restricted(child, authored=True)
                       for child in outer.iterdescendants() if isinstance(child.tag, str))
            ):
                # A density renderer can restart the list at one even when
                # its unverified layout cannot safely be copied as HTML.
                _suppress_ordinals(ordered)
                warnings.append("번호 목록의 공개된 구조를 확인할 수 없어 번호 표시는 생략했습니다.")
                continue
            if not outer.xpath("ancestor::pre|ancestor::code|ancestor::table"):
                literal_lists[outer] = None

    def in_literal_list(node):
        return bool(literal_lists) and any(parent in literal_lists for parent in node.iterancestors())

    for node in inline_prose_marks:
        tag = "strong" if node.tag in {"strong", "b"} else "em"
        inline_text = re.sub(r"[ \t\r\n\f]+", " ", node.text)
        replace_node(node, f"<{tag}>{escape(inline_text, quote=False)}</{tag}>", "inline_prose_emphasis")

    # A preformatted block can contain real mathematical markup rather than
    # literal executable code. Protect its complete structure before extracting
    # MathML/superscripts or flattening ordinary pre text; nested code fences
    # would otherwise collide when protected MathML is restored inside a pre.
    for node in list(content.xpath('.//pre[.//sup or .//sub or .//*[local-name()="math"]]')):
        if node.getparent() is None or not any(parent is content for parent in node.iterancestors()):
            continue
        if in_literal_list(node):
            continue  # Keep safe semantic tags inside the literal clause block.
        math_count += len(node.xpath('.//sup|.//sub|.//*[local-name()="math"]'))
        semantic = copy.deepcopy(node)
        for script in list(semantic.xpath(".//script")):
            if script.get("type", "").lower().startswith("math/tex"):
                # Keep explicit source TeX inert inside the retained HTML.
                literal = lxml_html.Element("code")
                literal.set("data-source-math-format", script.get("type"))
                literal.text, literal.tail = script.text or "", script.tail
                script.getparent().replace(script, literal)
                math_count += 1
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
                    value = element.get(attribute, "").strip()
                    # Source literals remain relative where written. Only
                    # active schemes are removed; no source URL is invented.
                    if re.sub(r"[\x00-\x20\x7f]", "", value).lower().startswith(
                            ("javascript:", "vbscript:", "data:")):
                        del element.attrib[attribute]
        source = etree.tostring(semantic, encoding="unicode", with_tail=False)
        fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", source)), default=3))
        value = ("\n\n[수식 표기를 포함한 원문 서식 블록 — HTML 구조 보존]\n"
                 + fence + "html\n" + source + "\n" + fence + "\n\n")
        replace_node(node, value, "math_pre")
        warnings.append("pre 안의 위첨자·아래첨자·수식 태그를 원문 HTML 구조로 보존했습니다. 실행 코드 여부와 수식 의미는 확인하지 않았습니다.")

    for node in list(content.xpath('.//code[not(ancestor::pre)]')):
        # Inline code is source text, not a block-level fence. Trafilatura's
        # Markdown conversion otherwise turns some <code> words into fenced
        # blocks and consumes adjacent narrative. Preserve literal backticks
        # with a longer delimiter, using CommonMark's single padding space.
        if node.getparent() is None or node.get("data-tex") or node.xpath(
                './/sup|.//sub|.//*[local-name()="math"]|ancestor::*[local-name()="math"]'):
            continue
        if in_literal_list(node):
            continue  # Addressable clauses keep the source inline code tag.
        if any(preserve_tables or render_tables
               or (not density_lists and table.xpath('.//*[@rowspan or @colspan]'))
               or (density_lists and _has_real_span(table))
               or (public_disclosures and table.xpath(f'ancestor::details[@{_DISCLOSURE_ATTRIBUTE}]'))
               for table in node.xpath('ancestor::table')):
            continue  # Keep original <code> inside tables retained as HTML or rendered by markdownify.
        text = node.text_content().replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
        if not text:
            node.drop_tag()
            continue
        fence = "`" * max(1, max((len(run) + 1 for run in re.findall(r"`+", text)), default=1))
        pad = " " if (text.startswith("`") or text.endswith("`")
                      or (text.startswith(" ") and text.endswith(" ") and text.strip())) else ""
        replace_node(node, fence + pad + text + pad + fence, "inline_code")

    for node in list(content.xpath('.//script[starts-with(translate(@type,"MATH/TEX","math/tex"),"math/tex")]'
                                   '|.//*[local-name()="math"]|.//*[@data-tex and string-length(@data-tex)>0]')):
        if node.getparent() is None:
            continue
        math_count += 1
        mathml = None
        if node.get("data-tex"):
            value = "\\(" + node.get("data-tex") + "\\)"
        elif node.tag == "script":
            tex = node.text or ""
            display = "mode=display" in node.get("type", "")
            value = "$$\n" + tex + "\n$$" if display else "\\(" + tex + "\\)"
        else:
            annotations = node.xpath('.//*[local-name()="annotation" and contains(@encoding,"tex")]')
            if annotations:
                value = "\\(" + "".join(annotations[0].itertext()) + "\\)"
            else:
                mathml = etree.tostring(node, encoding="unicode", with_tail=False)
                value = "\n\n[MathML 원문 — 수식 의미와 렌더링 확인 필요]\n```xml\n" + mathml + "\n```\n\n"
                warnings.append("MathML은 원문 XML로 보존했습니다. 수식 렌더링과 의미는 직접 확인해야 합니다.")
            katex = _first(node.xpath('ancestor::*[' + _classes("katex") + '][1]'))
            if katex is not None:
                node = katex
        if in_literal_list(node):
            # Restored inside raw list HTML, source math must remain inert.
            value = escape(mathml if mathml is not None else value, quote=False).replace("\n", "&#10;")
            if mathml is not None:
                value = "<code>" + value + "</code>"
        replace_node(node, value, "math")
    # Math source scripts have already become inert placeholders. Remove all
    # remaining active elements before any raw table/superscript is retained.
    for node in list(content.xpath(".//script|.//iframe")):
        _drop(node)
    for node in list(content.xpath(".//pre")):
        if node.getparent() is None:
            continue
        if in_literal_list(node):
            code_count += 1
            continue  # Keep the literal preformatted block within the clause.
        code = node.text_content()
        if density_lists and not code.strip():
            _drop(node)
            continue
        fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", code)), default=3))
        replace_node(node, "\n\n" + fence + "\n" + code.rstrip("\n") + "\n" + fence + "\n\n", "code")
        code_count += 1
    for node in list(content.xpath(".//sup|.//sub")):
        if node.getparent() is None:
            continue
        # Semantic grouping is essential: A<sup>-1</sup> is an inverse, not A-1.
        semantic = copy.deepcopy(node)
        for element in semantic.iter():
            if isinstance(element.tag, str):
                allowed = {"href", "title"} if element.tag == "a" else set()
                for attribute in list(element.attrib):
                    if attribute not in allowed:
                        del element.attrib[attribute]
        value = etree.tostring(semantic, encoding="unicode", with_tail=False)
        replace_node(node, value, "math")
        math_count += 1
    table_selector = './/table' if preserve_tables or render_tables else './/table[.//*[@rowspan or @colspan]]'
    if public_disclosures and not (preserve_tables or render_tables):
        table_selector += f"|.//details[@{_DISCLOSURE_ATTRIBUTE}]//table"
    for node in list(content.xpath(table_selector)):
        if node.getparent() is None or not any(parent is content for parent in node.iterancestors()):
            continue
        if in_literal_list(node):
            continue
        disclosure_table = public_disclosures and node.xpath(f'ancestor::details[@{_DISCLOSURE_ATTRIBUTE}]')
        if ((render_tables and authored_tables)
                or (disclosure_table and density_lists and not preserve_tables)) and _simple_markdown_table(node):
            continue
        if (density_lists and not (preserve_tables or render_tables or disclosure_table)
                and node.find(".//table") is None
                and not _has_real_span(node)
                and node.find(".//*[@scope]") is None and node.find(".//*[@headers]") is None):
            for cell in node.xpath("./tr/*[@rowspan or @colspan]|./thead/tr/*[@rowspan or @colspan]"
                                   "|./tbody/tr/*[@rowspan or @colspan]|./tfoot/tr/*[@rowspan or @colspan]"):
                cell.attrib.pop("rowspan", None)
                cell.attrib.pop("colspan", None)
            continue
        for element in node.iter():
            # An authored empty corner is still a cell. XML's <th/> would
            # leave its HTML scope open and make later labels ambiguous.
            if authored_tables and element.tag in _TABLE_ELEMENTS and element.text is None and not len(element):
                element.text = ""
            for attribute in list(element.attrib):
                if attribute.lower().startswith("on") or attribute.lower() == "srcdoc":
                    del element.attrib[attribute]
        # A labelled table can be cited cell by cell: that check compares it with the source verbatim.
        table_html = (_plain_table_html(node) if density_lists and node.find(".//*[@scope]") is None
                      else etree.tostring(node, encoding="unicode", with_tail=False))
        table_html = re.sub(r"<span>(LOCALCRAWLERPROTECTED\d{6}TOKEN)</span>", r"\1", table_html)
        table_markers = re.findall(r"LOCALCRAWLERPROTECTED\d{6}TOKEN", table_html)
        disclosure_table = public_disclosures and node.xpath(f'ancestor::details[@{_DISCLOSURE_ATTRIBUTE}]')
        can_render = (render_tables or disclosure_table) and all(
            replacements.get(marker, ("", ""))[0].startswith(("<sup", "<sub")) for marker in table_markers
        )
        if can_render:
            # The HTML block has no blank source line that could end it inside
            # CommonMark. Drop active markup before returning clickable tables.
            for active in list(node.xpath(".//style|.//object|.//embed|.//form|.//svg|.//template|.//link"
                                         "|.//audio|.//video|.//source|.//track|.//picture")):
                _drop(active)
            for element in node.iter():
                for attribute in list(element.attrib):
                    if (attribute not in {"id", "name", "href", "src", "alt", "title", "class", "colspan",
                                         "rowspan", "scope", "headers", "width", "height", "lang", "dir"}
                            and not (authored_tables and element.tag in {"li", "ol"}
                                     and attribute in _RECOVERED_HTML_ATTRS[element.tag])
                            and not (element.tag == "details" and element.get(_DISCLOSURE_ATTRIBUTE)
                                     and attribute in {_DISCLOSURE_ATTRIBUTE, "open"})):
                        del element.attrib[attribute]
            if recovered_tables:
                # Strip layout-only wrappers from exported tables, then keep
                # each row on one line so the saved source stays navigable.
                for inline in node.xpath(".//span[not(@id)]"):
                    inline.drop_tag()
                for row in node.xpath(".//tr"):
                    for inline in row.iter():
                        if inline.tag in {"pre", "code"} or any(
                                parent.tag in {"pre", "code"} for parent in inline.iterancestors()):
                            continue
                        if inline.text:
                            inline.text = re.sub(r"[ \t\r\n]+", " ", inline.text)
                        if inline.tail:
                            inline.tail = re.sub(r"[ \t\r\n]+", " ", inline.tail)
                    row.tail = "\n"
                table_html = _recovered_html(node)
            else:
                table_html = etree.tostring(node, encoding="unicode", with_tail=False)
                table_html = re.sub(r"<span>(LOCALCRAWLERPROTECTED\d{6}TOKEN)</span>", r"\1", table_html)
            if authored_tables:
                # XML serialization escapes CR from original CRLF lines.
                table_html = table_html.replace("&#13;\n", "\n")
            table_html = re.sub(r"\n[ \t\r]*\n", "\n", table_html)
            value = "\n\n" + table_html + "\n\n"
        else:
            fence = "```"
            if authored_tables:
                protected = [replacements[marker][0] for marker in table_markers if marker in replacements]
                longest = max((len(run) for text in (table_html, *protected)
                               for run in re.findall(r"`+", text)), default=0)
                fence = "`" * max(3, longest + 1)
            value = ("\n\n[병합 셀이 있는 원문 표 — 행·열 관계 확인 필요]\n"
                     + fence + "html\n" + table_html + "\n" + fence + "\n\n")
        replace_node(node, value, "table")
        warnings.append("표의 줄·열 및 병합 구조를 유지하기 위해 원문 HTML로 보존했습니다. 시각적 배열은 검토하지 않았습니다."
                        if preserve_tables or render_tables or disclosure_table else
                        "rowspan/colspan 병합 표는 잘못된 Markdown 열로 변환하지 않고 원문 HTML로 보존했습니다.")
    for node in literal_lists:
        if not any(parent is content for parent in node.iterancestors()):
            continue
        value = _recovered_html(node)
        replace_node(node, "\n\n" + value + "\n\n", "density_list" if density_lists else "clause_list")
    for node in content.iter():
        if not isinstance(node.tag, str) or node.tag in {"script", "style", "code"}:
            continue
        for attribute in ("text", "tail"):
            value = getattr(node, attribute)
            if not value:
                continue
            def preserve(match):
                nonlocal math_count
                math_count += 1
                return token(match[0], "math")
            setattr(node, attribute, _TEX.sub(preserve, value))
    return replacements, math_count, code_count, warnings


@dataclass(frozen=True, slots=True)
class RenderOptions:
    """How one kind of page is written. The defaults are those of an ordinary page."""
    style: Literal["authored", "source", "springer"] = "authored"
    tables: Literal["simple", "spans", "html", "source"] = "simple"
    document_url: str = ""
    clause_lists: bool = False
    recovered_tables: bool = False
    disclosures: bool = False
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
    warnings: list[str]
    math_count: int = 0
    code_count: int = 0
    inline_code_count: int = 0
    math_pre_count: int = 0
    tables: int = 0
    complex_tables: int = 0
    withheld: bool = False        # something the page shows could not be written


_MARKER = re.compile(r"LOCALCRAWLERPROTECTED\d{6}TOKEN")


def render_markdown(content, options: RenderOptions) -> Rendered:
    """Write `content` (changed in the process) as Markdown. Code, math and tables stay where they stand."""
    from . import _html_markdown as writers  # markdownify is slow to import; a server that only searches never needs it

    authored = options.style == "authored"
    replacements, math_count, code_count, warnings = _protect_special_content(
        content, preserve_tables=options.tables == "source", render_tables=options.tables in {"simple", "html"},
        inline_prose_marks=options.prose_marks, authored_tables=options.tables == "simple",
        render_clause_lists=options.clause_lists, recovered_tables=options.recovered_tables,
        public_disclosures=options.disclosures,
    )
    settings = {"document_url": options.document_url, "clause_anchors": options.clause_lists} if authored else {
        "semantic_inline_html": options.semantic_inline_html,
        "transcript_inline_boundaries": options.transcript_inline_boundaries,
        "escape_literal_link_labels": options.escape_literal_link_labels,
        "federal_register_prose": options.federal_register_prose,
    }
    converter = {"authored": writers._AuthoredBodyMarkdownConverter, "source": writers._SourceMarkdownConverter,
                 "springer": writers._SpringerMarkdownConverter}[options.style]
    markdown = converter(
        heading_style="ATX", bullets="-", wrap=False, autolinks=options.autolinks, table_infer_header=False,
        keep_inline_images_in=list(options.inline_images), **settings,
    ).convert(lxml_html.tostring(content, encoding="unicode", with_tail=False))
    # A protected table may contain previously protected exponents/code. Expand
    # inner markers first, then restore outer blocks without leaking sentinels.
    contained = {inner for value, _ in replacements.values() for inner in _MARKER.findall(value)}
    for marker, (value, kind) in list(replacements.items()):
        replacements[marker] = (_MARKER.sub(lambda match: replacements.get(match[0], (match[0], ""))[0], value), kind)
    present = set(_MARKER.findall(markdown))
    markdown = _MARKER.sub(lambda match: replacements[match[0]][0] if match[0] in replacements else match[0], markdown)
    lost = [value for marker, (value, _) in replacements.items()
            if marker not in present and marker not in contained and value.strip()]
    if lost:
        warnings.append("일부 수식·코드·표의 원문 위치를 확인하지 못해 이 본문에서 제외했습니다.")
    kinds = Counter(kind for _, kind in replacements.values())
    return Rendered(
        markdown.strip(), warnings, math_count, code_count,
        kinds["inline_code"], kinds["math_pre"], kinds["table"],
        sum(kind == "table" and re.search(r"\s(?:rowspan|colspan)=", value) is not None
            for value, kind in replacements.values()),
        bool(lost),
    )
