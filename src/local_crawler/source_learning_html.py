"""Preserve complete HTML units on three observed publication templates."""

from __future__ import annotations

from base64 import b64decode
from binascii import Error as Base64Error
import copy
from dataclasses import dataclass, field
import re
from urllib.parse import parse_qs, unquote, urlsplit

from lxml import etree, html


@dataclass
class LearningSelection:
    content: html.HtmlElement
    adapter: str
    source_unit: dict
    metadata: dict = field(default_factory=dict)


def _class(name):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _one(node, selector):
    matches = node.xpath(selector)
    return matches[0] if len(matches) == 1 else None


def _text(node):
    return " ".join(node.text_content().split())


def learning_template(url):
    """Match only source-defined full article and chapter routes."""
    source = urlsplit(url)
    if source.hostname == "wals.info" and re.fullmatch(r"/chapter/[0-9]+", source.path):
        return "wals-chapter"
    if source.hostname == "apics-online.info" and re.fullmatch(r"/parameters/[0-9]+\.chapter\.html", source.path):
        return "apics-chapter"
    if (source.hostname == "iopn.library.illinois.edu"
            and re.fullmatch(r"/pressbooks/druguseandmisuse/chapter/[a-z0-9-]+/?", source.path)):
        return "illinois-pressbooks-chapter"
    if source.hostname == "journal.dcs.or.kr" and source.path == "/_common/do.php":
        query = parse_qs(source.query)
        article_id = query.get("aidx", [])
        if query.get("a") == ["full"] and len(article_id) == 1 and article_id[0].isdigit():
            return "dcs-nurimedia-article"
    return None


def _section_anchor(target):
    # The extractor emits these generated markers as inert HTML anchors.
    return html.Element("a", id=target, attrib={"data-local-learning-target": "true"})


def _local_fragments(content):
    """Retain links to unambiguous targets that the selected unit contains."""
    targets = {}
    seen = set()
    for node in content.xpath('.//*[@id]|.//a[@name]'):
        target = node.get("id") or node.get("name")
        if not target or not re.fullmatch(r"[\w.:-]{1,180}", target):
            continue
        if target not in seen:
            targets[target] = node
            seen.add(target)
        else:
            targets.pop(target, None)
    linked = set()
    for link in content.xpath('.//a[starts-with(@href, "#") and not(ancestor::template)]'):
        target = link.get("href")[1:]
        if target in targets:
            linked.add(target)
            link.set("data-local-learning-call", "true")
    for target, node in targets.items():
        if node.tag not in {"h1", "h2", "h3", "h4", "h5", "h6"} and target not in linked:
            continue
        if node.get("data-local-learning-target") == "true":
            continue
        marker = _section_anchor(target)
        if node.tag == "a" and not _text(node):
            marker.tail = node.tail
            node.getparent().replace(node, marker)
        else:
            node.attrib.pop("id", None)
            marker.tail, node.text = node.text, None
            node.insert(0, marker)


def _typology(root, url, adapter):
    source = urlsplit(url)
    apics = adapter == "apics-chapter"
    body_id = "r-parameter_alt" if apics else "r-contribution"
    region = _one(root, f'//body[@id="{body_id}"]/div[' + _class("container-fluid")
                  + '][./abbr[' + _class("unapi-id") + ']]/div[' + _class("row-fluid")
                  + ']/div[' + _class("span8") + '][./h2]')
    if region is None:
        return None
    title = _one(region, './h2')
    unapi = _one(region.getparent().getparent(), './abbr[' + _class("unapi-id") + '][@title]')
    expected_path = source.path.removesuffix(".chapter.html") if apics else source.path
    identity = urlsplit(unquote(unapi.get("title"))) if unapi is not None else None
    if (title is None or not _text(title) or identity is None or
            (identity.hostname, identity.path) != (source.hostname, expected_path)):
        return None
    if apics:
        section = _one(region, './div[./h4[starts-with(@id, "section-")]][.//p]')
        chapter = expected_path.rsplit("/", 1)[-1]
        if section is None or not _text(title).startswith(f"Chapter {chapter}:"):
            return None
        author_panel = _one(region.getparent(), './div[@id="sidebar"]/div[h3[normalize-space()="Authors"]]')
        author = None
        if author_panel is not None:
            author = " ".join(part for text in author_panel.xpath("./h3/following-sibling::text()")
                              if (part := " ".join(text.split())))
        authors = [author] if author else []
        author_provenance = "APiCS chapter sidebar Authors field" if authors else None
    else:
        section = _one(region, './div[@id="description"][.//p]')
        if section is None or not _text(title).startswith("Chapter "):
            return None
        authors = [_text(link) for link in region.xpath('./p//a[' + _class("Contributor") + ']') if _text(link)]
        author_provenance = "WALS chapter Contributor byline" if authors else None

    content = copy.deepcopy(region)
    references = _one(region.getparent(), './div[@id="sidebar"]/div[h3[normalize-space()="References"]]'
                      '[.//li[normalize-space()]]')
    if references is not None:
        references = copy.deepcopy(references)
        if apics:
            for layout in references.xpath('./dl[./dt and not(./dt[normalize-space()])]'):
                for term in layout.xpath('./dt'):
                    term.drop_tree()
                for definition in layout.xpath('./dd'):
                    definition.drop_tag()
                layout.drop_tag()
        content.append(references)
    if apics:
        for link in content.xpath('.//h4/a[@href="#top" or ' + _class("headerlink") + ']'):
            link.drop_tree()
        for link in content.xpath('.//a[' + _class("ref-link") + '][@data-content and not(@href)]'):
            key = link.get("data-content")
            if re.fullmatch(r"[\w.-]{1,100}", key) and content.xpath('.//li[@id=$target]', target=f"ref-{key}"):
                link.set("href", f"#ref-{key}")
        for box in content.xpath('.//div[' + _class("gloss-box") + ']'):
            _interlinear_table(box)
    _local_fragments(content)
    return LearningSelection(content, adapter, {
        "type": "reference_book_chapter", "scope": "single_source_page",
        "source_page_id": expected_path.rsplit("/", 1)[-1],
        "chapter_assembly_performed": False, "provenance": "CLLD chapter route and unapi identity",
    }, {
        "title": _text(title), "authors": authors, "title_provenance": "CLLD chapter heading",
        "author_provenance": {"source": author_provenance} if author_provenance else None,
    })


def _interlinear_table(box):
    """Keep each morpheme in the same column as its published gloss."""
    units = box.xpath('./div[' + _class("gloss-unit") + ']')
    pairs = [(_one(unit, './div[' + _class("morpheme") + ']'),
              _one(unit, './div[' + _class("gloss") + ']')) for unit in units]
    if (not pairs or box.text and box.text.strip() or len(units) != len(box)
            or any(len(unit) != 2 or unit.text and unit.text.strip() or unit.tail and unit.tail.strip()
                   for unit in units)
            or any(node is None or node.tail and node.tail.strip() for pair in pairs for node in pair)):
        return
    table = html.Element("table", attrib={"class": "gloss-box"})
    for index in range(2):
        row = html.Element("tr")
        for pair in pairs:
            cell = copy.deepcopy(pair[index])
            cell.tag = "td"
            cell.tail = None
            row.append(cell)
        table.append(row)
    table.tail = box.tail
    box.getparent().replace(box, table)


_GLOSSARY_ID = re.compile(r"term_([0-9]+)_[0-9]+")
_SVG = "{http://www.w3.org/2000/svg}"
_MARKER_STYLE = re.compile(
    r"(?:stroke:black; fill:#[0-9a-fA-F]{6};"
    r"|fill:#[0-9a-fA-F]{6};stroke:black;stroke-width:1px;"
    r"stroke-linecap:round;stroke-linejoin:round;opacity:None;)"
)


def clld_table_marker(image, adapter):
    """Keep the exact inert SVG legend symbols of the captured CLLD tables."""
    source = image.get("src", "")
    prefix = "data:image/svg+xml;base64,"
    if (adapter not in {"wals-chapter", "apics-chapter"} or not source.startswith(prefix)
            or len(source) > 2048 or not image.xpath("ancestor::table")):
        return False
    try:
        svg = etree.fromstring(b64decode(source[len(prefix):], validate=True),
                               etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    except (ValueError, Base64Error, etree.XMLSyntaxError):
        return False
    if (svg.tag != _SVG + "svg" or svg.getroottree().docinfo.doctype
            or set(svg.attrib) != {"width", "height"} or len(svg) != 1
            or not all(re.fullmatch(r"[0-9]{1,3}", value) for value in svg.attrib.values())
            or (svg.text or "").strip()):
        return False
    mark = svg[0]
    if len(mark) or (mark.text or "").strip() or (mark.tail or "").strip() or not _MARKER_STYLE.fullmatch(
            mark.get("style", "")):
        return False
    if mark.tag == _SVG + "circle":
        return set(mark.attrib) == {"cx", "cy", "r", "style"} and all(
            re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", mark.get(key, "")) for key in ("cx", "cy", "r"))
    return (mark.tag == _SVG + "path" and set(mark.attrib) == {"d", "style"}
            and bool(re.fullmatch(r"[MLHV0-9 .-]{1,100}", mark.get("d", ""))))


def _pressbooks(root, url, adapter):
    source = urlsplit(url)
    canonical = _one(root, '//head/link[@rel="canonical"][@href]')
    identity = urlsplit(canonical.get("href")) if canonical is not None else None
    chapter = _one(root, '//body[' + _class("single-chapter") + ']/descendant::main[@id="main"]'
                   '/*[@id="content"]/section[@data-type="chapter" and ' + _class("type-chapter") + ']')
    if (identity is None or (identity.hostname, identity.path.rstrip("/")) !=
            (source.hostname, source.path.rstrip("/")) or chapter is None):
        return None
    heading = _one(chapter, './header/h1[' + _class("entry-title") + ']')
    post_classes = [class_name for class_name in chapter.get("class", "").split()
                    if re.fullmatch(r"post-[0-9]+", class_name)]
    if (heading is None or not heading.xpath('./span[normalize-space()]')
            or not chapter.xpath('./p[normalize-space()]') or len(post_classes) != 1):
        return None
    post_id = post_classes[0].removeprefix("post-")
    content = copy.deepcopy(chapter)
    calls = {}
    for link in content.xpath('.//a[' + _class("glossary-term")
                              + '][@aria-haspopup="dialog" and starts-with(@href,"#term_")]'):
        match = _GLOSSARY_ID.fullmatch(link.get("href")[1:])
        if match and match[1] == post_id and _text(link):
            calls.setdefault(match[0], []).append(link)
    for glossary in content.xpath('./div[' + _class("glossary") + ']'):
        for template in list(glossary.xpath('./template[@id]')):
            target = template.get("id")
            dialog = _one(template, './div[@role="dialog" and ' + _class("glossary__definition") + ']')
            definition = _one(dialog, './div[@tabindex="-1"]') if dialog is not None else None
            if (target not in calls or len(content.xpath('.//*[@id=$target]', target=target)) != 1
                    or definition is None or dialog.get("data-id") != target or not _text(definition)):
                continue
            label = html.Element("p")
            label.append(_section_anchor(target))
            term = html.Element("strong")
            term.text = _text(calls[target][0])
            label.append(term)
            block = copy.deepcopy(definition)
            block.attrib.pop("tabindex", None)
            block.insert(0, label)
            block.tail = template.tail
            glossary.replace(template, block)
        for label in glossary.xpath('./span[@id="definition" and ' + _class("screen-reader-text") + ']'):
            label.drop_tree()
    for template in list(content.xpath('.//template')):
        template.drop_tree()

    _local_fragments(content)
    return LearningSelection(content, adapter, {
        "type": "textbook_chapter", "scope": "single_source_page", "source_page_id": post_id,
        "chapter_assembly_performed": False, "provenance": "Pressbooks canonical chapter and post ID",
    })


def _dcs(root, url, adapter):
    article_id = parse_qs(urlsplit(url).query)["aidx"][0]
    if _one(root, '//*[@id="quote_view" and @data-domain="dcs" and @data-idx="'
            + article_id + '"]') is None:
        return None
    paper = _one(root, '//div[' + _class("NURIMEDIAXML") + '][./div[@id="article-level-0-body"]]')
    if paper is None:
        return None
    front = _one(paper, './div[@id="article-level-0-front"]')
    body = _one(paper, './div[@id="article-level-0-body"][./div[.//p]]')
    if front is None or body is None:
        return None
    doi = _one(root, '//head/meta[@name="dc.identifier"][@content]')
    if doi is None or not re.fullmatch(r"10\.9728/dcs\.[A-Za-z0-9.]+", doi.get("content"), re.I):
        return None
    if not front.xpath('.//a[@href=$doi]', doi="https://doi.org/" + doi.get("content")):
        return None
    titles = front.xpath('.//span[' + _class("tl-document") + '][normalize-space()]')
    if not titles:
        return None
    authors = [_text(author) for author in front.xpath('.//div[@id="enNameColon"]/span['
                                                      + _class("capture-id") + ']/span[' + _class("gen") + ']')
               if _text(author)]
    content = html.Element("article")
    for region in paper.xpath('./div[starts-with(@id,"article-level-0-")]'):
        content.append(copy.deepcopy(region))
    copied_front = content.xpath('./div[@id="article-level-0-front"]')[0]
    for node in copied_front.xpath('.//*[@id="crossMark" or @id="crossmark-dialog"'
                                    ' or @id="citedLink" or @id="citedLinkList"]'):
        node.drop_tree()
    # The front and reference tables are named Nurimedia layout wrappers.
    # Promote their cells into ordinary blocks. Authored data tables remain.
    for table in content.xpath('./div[@id="article-level-0-front" or @id="article-level-0-back"]/table['
                               + _class("fm") + ' or ' + _class("bm") + ']'):
        for row in table.xpath('./tr|./tbody/tr|./thead/tr'):
            for cell in row.xpath('./td|./th'):
                cell.tag = "div"
            row.tag = "div"
        for wrapper in table.xpath('./tbody|./thead'):
            wrapper.tag = "div"
        table.tag = "div"
    for stray in copied_front.xpath('./tr|./td|./tr/td'):
        stray.tag = "div"
    for node in copied_front.xpath('.//span[' + _class("tl-document") + ']'):
        node.tag = "h1" if _text(node) == _text(titles[0]) else "h2"
    for node in content.xpath('./div[@id="article-level-0-body"]//span[' + _class("tl-main-part") + ']'
                              '|./div[@id="article-level-0-back"]//span[' + _class("tl-main-part") + ']'):
        node.tag = "h2"
    for node in content.xpath('./div[@id="article-level-0-body"]//span[' + _class("tl-lowest-section1") + ']'):
        node.tag = "h3"
    _dcs_figures(root, content, article_id)
    _local_fragments(content)
    return LearningSelection(content, adapter, {
        "type": "journal_article", "scope": "single_source_page", "source_page_id": article_id,
        "provenance": "Nurimedia article front/body and matching source DOI",
    }, {
        "title": _text(titles[0]), "authors": authors,
        "title_provenance": "Nurimedia article front tl-document",
        "author_provenance": {"source": "Nurimedia article front first-language byline"} if authors else None,
    })


def _dcs_figures(root, content, article_id):
    # Opaque JS runs on this source page, but the saved template contains a
    # literal same-article prefix for exactly these two image classes.
    image_prefix = f"/xml//{article_id}/"
    script_prefix = f'return "{image_prefix}" + src;'
    if not any(script_prefix in text and '"div.NURIMEDIAXML img"' in text
               for text in root.xpath('//script/text()')):
        return
    for image in content.xpath('.//img[' + _class("graphic_p") + ' or ' + _class("xml_graphic") + ']'):
        filename = image.get("src", "")
        if re.fullmatch(r"[A-Za-z0-9_-]+\.(?:jpeg|jpg|gif|png|svg)", filename, re.I):
            image.set("src", image_prefix + filename)
        parent = image.getparent()
        label = _one(parent, './span[' + _class("label") + ']')
        caption = _one(parent, './span[' + _class("capture-id") + ']')
        if (parent.tag == "div" and label is not None and caption is not None
                and "xml_graphic" in image.get("class", "").split()
                and all(node.tag in {"br", "span"} for node in list(parent)[parent.index(label):])):
            parent.tag = "figure"
            # Keep the original caption spans and line break inside a
            # figcaption so the image index can associate their text.
            figcaption = html.Element("figcaption")
            parent.insert(parent.index(label), figcaption)
            for node in list(parent)[parent.index(figcaption) + 1:]:
                figcaption.append(node)


def select_learning_html(root, url, adapter):
    if adapter in {"wals-chapter", "apics-chapter"}:
        return _typology(root, url, adapter)
    if adapter == "illinois-pressbooks-chapter":
        return _pressbooks(root, url, adapter)
    if adapter == "dcs-nurimedia-article":
        return _dcs(root, url, adapter)
    return None
