"""Find the region of a page that holds its text, from the structure its author wrote."""

from __future__ import annotations

import copy
import re
from typing import NamedTuple
from urllib.parse import urlsplit

from lxml import html as lxml_html

from .html_body import _article_header_parts, _body_heading, _heading_matches_title, _matches_document_heading
from .html_dom import (
    _ARTICLE_BODY_CLASSES, _BODY_HEADING, _HEADING_INLINE, _HEADING_TAG, _REGION_PROSE, _SPACE, _TABLE_ELEMENTS,
    _carries_on, _classes, _drop, _first, _form_visible_text, _login_form, _login_marker, _prose_size, _search_or_login_form,
    _text,
)
from .html_sites import _nikl_header, _prepare_nikl, _purdue_owl_lesson_body, _rmit_lesson_body
from .html_visibility import (
    _HEADING_HIDDEN_STYLE, _body_chrome, _body_identity_tokens, _body_restricted, _body_visible,
    _disclosure_restricted, _notice_excluded, _record_visible, _recovery_visible, _visible_body_nodes,
)
from .source_federal_register import select_federal_register
from .source_public_domain_review import prepare_essay_body, select_essay_view
from .source_sapiens import select_sapiens
from .source_scholarly_html import select_scholarly_html
from .source_springer_html import select_springer_html

_REGION_CANDIDATES = 200


def _generic_region(root):
    """The first article, unless it is a nearly empty box or one card in a long list.

    Many news templates use <article> for the logo, the byline and every related card as well.
    Another region is taken only when it holds far more prose, so ordinary pages are unaffected.
    """
    articles = root.xpath("//article")[:_REGION_CANDIDATES]
    if articles and sum(map(_prose_size, articles)) >= _REGION_PROSE:
        # A comment, a dialog or a teaser in the page frame is an <article> in many templates too.
        articles = [article for article in articles if not _side_article(article)]
    main, body = _first(root.xpath("//main")), _first(root.xpath("//body"))
    body = body if body is not None else root
    if main is not None and main.getparent() is not None and 2 * _prose_beside(main) >= _prose_size(main):
        main = main.getparent()     # only one section among equals carries the tag
    first = articles[0] if articles else main if main is not None else body
    if first is body:
        return first
    if articles and _one_of_many(first, articles):
        box, around = first.getparent(), main if main is not None else body
        inside, whole = _prose_size(box), _prose_size(around)
        # Else they are cards on a wider page: most of it, or paragraphs of its own, stand beside them.
        return box if 2 * inside >= whole and (main is None or whole - inside < 2 * _REGION_PROSE) else around
    if (together := _continued(first, articles)) is not None:
        return together
    size = _prose_size(first)
    if size >= 1500:
        return first

    def richer(other):
        return other >= max(2 * _REGION_PROSE, 10 * size)

    sizes = [_prose_size(article) for article in articles]
    whole = body if main is None or richer(_prose_size(body)) and not richer(_prose_size(main)) else main
    if size < _REGION_PROSE:
        best = max(sizes, default=0)
        if richer(best):
            return articles[sizes.index(best)]
        if richer(_prose_size(whole)):
            return whole
        # Front pages keep their words inside links; an empty first box is not the page either.
        seen, around = _prose_size(first, links=True), _prose_size(whole, links=True)
        cards = [article for article in articles if article.get("class") == first.get("class")
                 and main in article.iterancestors() and _prose_size(article, links=True)] if whole is main else ()
        return whole if around >= (max(40, 3 * seen) if len(cards) > 2 else max(600, 5 * seen)) else first
    siblings = [other for article, other in zip(articles, sizes, strict=True)
                if article.getparent() is first.getparent() and size / 4 <= other < 4 * size]
    # A listing repeats similar cards side by side; one of them is not the page.
    if len(siblings) >= 5 and max(sizes) < 4 * size:
        return whole
    return whole if _prose_size(whole) >= max(1000, 3 * size) else first


def _one_of_many(first, articles) -> bool:
    """Whether the page is made of articles side by side: the posts of a blog, or the parts of one long text.

    Below a story, some sites load the next stories in full. There the title of the page is the first story's.
    """
    size = _prose_size(first)
    beside = [_prose_size(article) for article in articles if article is not first
              and article.getparent() is first.getparent()]
    if sum(beside) < max(size, 2 * _REGION_PROSE) or sum(4 * other >= size for other in beside) < 2:
        return False
    title = _letters(first.getroottree().getroot().findtext(".//title") or "")
    heading = _first(first.xpath("(.//h1|.//h2|.//h3)[1]"))
    heading = _letters(heading.text_content()) if heading is not None else ""
    return not (len(heading) >= 4 and (heading in title or len(title) >= 4 and title in heading))


def _continued(first, articles):
    """What holds all parts of a long text, or None if it stands in one article."""
    if first.tag != "article" or _prose_size(first) < 2 * _REGION_PROSE:
        return None
    parts = [article for article in articles if article is not first and first not in article.iterancestors()
             and _carries_on(article) and not any(
                 _NON_DOCUMENT_PANEL.search(f"{node.get('class') or ''} {node.get('id') or ''}")
                 for node in (article, *article.iterancestors()) if node.tag not in {"body", "html"})]
    if not parts:
        return None
    around = [set(article.iterancestors()) for article in parts]
    return next((node for node in first.iterancestors() if all(node in nodes for nodes in around)), None)


def _letters(text: str) -> str:
    return "".join(filter(str.isalnum, text)).casefold()


def _prose_beside(region) -> int:
    """Characters in the sections next to a region, without the frame of the page."""
    return sum(_prose_size(node) for node in region.getparent()
               if node is not region and node.tag in {"section", "article", "div"} and not _side_article(node))


def _side_article(node) -> bool:
    if node.get("itemprop", "").strip().lower() == "comment":
        return True
    for current in (node, *node.iterancestors()):
        if current.tag in {"aside", "footer", "nav", "noscript", "template"} or current.get("role", "").lower() in {"dialog", "alertdialog"}:
            return True
        tokens = _body_identity_tokens(current) if current.tag not in {"body", "html"} else set()
        if any(token.startswith(("comment", "modal", "popup", "loginmodal", "announcement-bar", "share-", "social")) for token in tokens):
            return True
    return False


def _select_content(root, url: str):
    host = (urlsplit(url).hostname or "").lower()
    path = urlsplit(url).path
    federal_register = select_federal_register(root, url)
    if federal_register is not None:
        return federal_register[0], "federal-register-document", federal_register[0]
    pdr_essay = select_essay_view(root, url)
    if pdr_essay is not None:
        content = prepare_essay_body(pdr_essay)
        return content, "public-domain-review-essay", content
    sapiens = select_sapiens(root, url)
    if sapiens is not None:
        return sapiens[0], "sapiens-article", sapiens[0]
    scholarly = select_scholarly_html(root, url)
    if scholarly is not None:
        return scholarly
    springer = select_springer_html(root, url)
    if springer is not None:
        return springer
    rmit = _rmit_lesson_body(root, url)
    if rmit is not None:
        return rmit, "rmit-learning-lab-lesson", rmit
    purdue_owl = _purdue_owl_lesson_body(root, url)
    if purdue_owl is not None:
        return purdue_owl, "purdue-owl-lesson", purdue_owl
    if host == "ocw.mit.edu" and re.match(r"^/ans7870/6/6\.005/[^/]+/classes/", path):
        main = _first(root.xpath('//main[' + _classes("container-fluid") + ']'))
        if main is not None:
            content = copy.deepcopy(main)
            return content, "mit-course-reading", content
    nikl = _nikl_header(root, url)
    if nikl:
        container = _prepare_nikl(_first(root.xpath("//body")), nikl)
        return container, "nikl-legacy-article", container
    if host in {"openstax.org", "www.openstax.org"} and path.startswith("/books/"):
        # Modern OpenStax pages mark their authored page/composite-page content.
        # Keep link-rich objectives, notes, captions and glossary definitions;
        # an article-density filter discards these teaching structures.
        main = _first(root.xpath('//main//*[@data-book-content="true"]'))
        if main is None:
            main = _first(root.xpath('//main//*[@id="main-content"]'))
        if main is not None:
            container = copy.deepcopy(main)
            for button in list(container.xpath('.//button[' + _classes("image-button-wrapper") + '][.//img]')):
                button.drop_tag()
            return container, "openstax-textbook", container
    if host == "ocw.mit.edu" and path.startswith("/courses/"):
        main = _first(root.xpath('//*[@id="course-content-section"]'))
        if main is not None:
            return copy.deepcopy(main), "mit-ocw-section", main
        main = _first(root.xpath('//*[@id="course-main-content"]'))
        resource = _first(root.xpath('//*[' + _classes("resource-page-container") + ']'))
        if "/resources/" in path and resource is not None:
            container = lxml_html.Element("section")
            heading = _first(root.xpath('//*[@id="course-title"]'))
            if heading is not None:
                container.append(copy.deepcopy(heading))
            container.append(copy.deepcopy(resource))
            return container, "mit-ocw-resource", container
        if main is not None and main.xpath('.//*[@id="course-description"]'):
            selected = copy.deepcopy(main)
            # Responsive desktop/mobile and search variants repeat entire blocks.
            for node in selected.xpath('.//*[@id="collapsed-description"]'
                                       '|.//*[@data-search-variant="learn"]'):
                node.drop_tree()
            for node in selected.xpath('.//button|.//i'):
                node.drop_tree()
            return selected, "mit-ocw-home", root
        description = _first(root.xpath('//*[@id="course-description"]'))
        if description is not None:
            selected = copy.deepcopy(description)
            for node in selected.xpath('.//*[@id="collapsed-description"]|.//button'):
                node.drop_tree()
            return selected, "mit-ocw-home", root
    if host == "see.stanford.edu" and "/transcripts/" in path.lower():
        body = _first(root.xpath("//body"))
        return copy.deepcopy(body if body is not None else root), "stanford-see-transcript", root
    if host == "oyc.yale.edu":
        region = _first(root.xpath('//*[' + _classes("layout-content") + ']'))
        if region is None:
            region = _first(root.xpath("//main"))
        if region is not None:
            container = copy.deepcopy(region)
            included = set(region.iter())
            supplementary = root.xpath('//*[@id="block-yale-oyc-views-block-session-resource-files-block-1"]'
                                       '|//*[' + _classes("field--name-field-session-assignment") + ']')
            for supplement in supplementary:
                if "field--name-field-session-assignment" in supplement.get("class", "").split():
                    parent = supplement.getparent()
                    if parent is not None and any(_text(heading).casefold() == "assignment"
                                                  for heading in parent.xpath("./h2")):
                        # Preserve the observed source label with its reading list.
                        supplement = parent
                if supplement not in included:
                    container.append(copy.deepcopy(supplement))
                    included.update(supplement.iter())
            # Yale embeds the entire hidden transcript inside the download table's
            # Transcript cell. A Markdown table would flatten every paragraph,
            # blockquote and verse line. Move only this identified transcript out
            # of the layout table; genuine data tables remain untouched.
            for transcript in list(container.xpath('.//*[@id="inline_content"]')):
                tables = [table for table in transcript.xpath("ancestor::table")
                          if any(ancestor is container for ancestor in table.iterancestors())]
                if tables:
                    outer_table = tables[0]
                    parent = outer_table.getparent()
                    parent.insert(parent.index(outer_table) + 1, transcript)
            return container, "yale-open-course", container
    if host in {"www.cmu.edu", "cmu.edu"} and path.startswith("/teaching"):
        main = _first(root.xpath('//*[@id="content"]'))
        if main is not None:
            container = copy.deepcopy(main)
            for node in list(container.xpath('.//*[@id="footer-grid"]|.//*[' + _classes("breadcrumbs") + ']')):
                _drop(node)
            return container, "cmu-teaching", container
    if host == "see.stanford.edu" and path.lower().startswith("/course/"):
        container = lxml_html.Element("section")
        for selector in ('//*[@class and ' + _classes("page-title") + ']',
                         '//*[' + _classes("video-player") + ']',
                         '//*[@id="course-details"]', '//*[@id="course-sessions"]'):
            node = _first(root.xpath(selector))
            if node is not None:
                container.append(copy.deepcopy(node))
        if len(container):
            for node in container.xpath('.//a[starts-with(@href,"#")]'):
                if _text(node).casefold() in {"show all", "hide all", "collapse all", "expand all"}:
                    node.drop_tree()
            return container, "stanford-see-course", container
    if host == "cs229.stanford.edu":
        info = _first(root.xpath('//*[@id="info"]'))
        if info is not None:
            container = lxml_html.Element("section")
            banner = _first(root.xpath('//*[' + _classes("jumbotron") + ']'))
            if banner is not None:
                container.append(copy.deepcopy(banner))
            container.append(copy.deepcopy(info))
            return container, "stanford-cs229-course", container
    # Generic news/blog pages keep Trafilatura's article selection. The main
    # candidate is also used for contextual figures, code and math provenance.
    main = _generic_region(root)
    return copy.deepcopy(main), "generic", main


def _structured_article_body(region, body, title):
    # A plain article-body does not need a subheading to contain authored
    # structure. Require a real title, prose outside links and a specific
    # structure that article-density selection can discard or flatten.
    paragraphs = body.xpath("./p[.//text()[not(ancestor::a) and normalize-space()]]")
    if len(paragraphs) < 2:
        return False
    prose = (node for node in paragraphs if _body_visible(node))
    if next(prose, None) is None or next(prose, None) is None:
        return False
    heading = _body_heading(region, body, title)
    if heading is None or not _matches_document_heading(heading):
        return False
    parent = heading.getparent()
    if parent is not region and parent.tag != "header":
        return False
    # The class is weaker evidence than articleBody. Do not narrow the
    # selection past a separate source paragraph, note or other visible block.
    if (region.text or "").strip() or any(
        (node.tail or "").strip() or (
            node not in (body, parent, heading) and node.tag != "article"
            and _body_visible(node) and _text(node)
        ) for node in region
    ):
        return False
    if parent.tag == "header" and len(_article_header_parts(heading)) > 1:
        return True
    return any(_body_visible(node) for node in body.xpath(
        "./p[count(.//br) >= 2]|./blockquote[normalize-space()]|./figure/figcaption[normalize-space()]"
        "|./ol/li[.//text()[not(ancestor::a) and normalize-space()]]"
    )) or any(_notice_table(table) for table in body.iterchildren("table"))


def _authored_document_scope(region, title):
    """Require structural evidence before replacing article-density extraction."""
    if not _body_visible(region):
        return None
    if region.tag == "body":
        # A legacy standalone document can use a plain wrapper instead of
        # main/article. Its heading and prose must belong to the same wrapper
        # as the headed sections and data table.
        containers = _visible_body_nodes(
            region, "./div[h1 and p and count(section[h2 and p]) >= 2 and .//table[.//th]]",
        )
        matches = [node for node in containers
                   if len(node.findall("h1")) == 1
                   and _heading_matches_title(node.find("h1"), title)]
        return matches[0] if len(matches) == 1 else None
    if region.tag == "article":
        # Qualified source structures that a density filter would flatten.
        heading = region.find("h1")
        if (heading is not None and region.xpath("./table[caption and .//th]")
                and all(node.tag in {"h1", "p", "ol", "ul", "table"} for node in region)
                and region.xpath(".//h1") == [heading] and _recovery_visible(heading)
                and _matches_document_heading(heading)
                and len(_visible_body_nodes(region, "./p[.//text()[not(ancestor::a) and normalize-space()]]")) >= 2
                and any(_notice_table(table) for table in region.iterchildren("table"))):
            # A directly authored table can lack an article-body wrapper.
            # Preserve its caption and cell coordinates along with the prose.
            return region
        prose_sections = "./section[h2 and count(p[normalize-space()]) >= 2]"
        if (region.xpath(".//table[caption and .//tr[th and td]]") and region.xpath(prose_sections)
                or region.xpath(".//aside[dl[dt and dd] and figure[figcaption]]")
                and region.xpath("./header/h1") and region.xpath(".//section[h2 and .//p]")
                or len(_visible_body_nodes(region, "./div[@id][h1 and p and .//pre]")) >= 2):
            return region
        declared = _visible_body_nodes(
            region, "./div[" + _classes("article-body") + " or " + _classes("bodycopy") + "][.//p and .//h2]",
        )
        if len(declared) == 1:
            # The article wrapper can carry a separately declared byline.
            if region.xpath("./h1") and _visible_body_nodes(
                    region, "./div[" + _classes("byline") + "][p]"):
                return region
            return declared[0]
        if not declared:
            candidates = [node for node in region.iterchildren("div", "section")
                          if _ARTICLE_BODY_CLASSES.intersection(node.get("class", "").split())
                          and _body_visible(node)]
            if len(candidates) == 1 and _structured_article_body(region, candidates[0], title):
                return candidates[0]
    if region.tag == "main":
        # A document shell can put its title and text in separate sibling
        # containers, with controls and notices between them.
        bodies = _visible_body_nodes(
            region, ".//div[" + _classes("content") + "][blockquote and p and h2 and table[.//th]]",
        )
        matches = []
        for body in bodies:
            titles = _visible_body_nodes(
                body.getparent(), "./div[" + _classes("content") + "][h1]/h1",
            )
            if len(titles) == 1 and _heading_matches_title(titles[0], title):
                matches.append(body)
        if len(matches) == 1:
            return matches[0]
        # Modular authored pages may give the main landmark its title in a
        # hero and use headed sections for the prose and its cited resources.
        titled = _visible_body_nodes(region, "./section//h1")
        sections = _visible_body_nodes(region, "./section[.//h2]")
        if (len(titled) == 1 and _heading_matches_title(titled[0], title) and len(sections) >= 3
                and any(len(_visible_body_nodes(section, ".//p[normalize-space()]")) >= 2
                        for section in _visible_body_nodes(region, "./section"))):
            return region
    return None


_NOTE_PREFIX = re.compile(r"(?:[※†‡]|\*{1,2}(?=\s)|(?:단|다만)[ ,，]|(?:except|unless|note)\b)", re.I)


def _notice_table(table, *, bulletin=False):
    """Require public row or column headings, actual data and normally a caption."""
    if ((not bulletin and table.find("caption") is None)
            or not _recovery_visible(table) or _notice_excluded(table)
            or any(_notice_excluded(node) for node in table.iterancestors())
            or table.xpath(".//table|.//form|.//input|.//button|.//select|.//textarea"
                           "|.//td//a[@href and not(starts-with(@href, '#'))]")):
        return False
    captions = table.findall("caption")
    rows = table.xpath(_RECOVERY_TABLE_ROWS)
    if len(captions) > 1 or not rows:
        return False

    def public_text(node):
        return any(isinstance(part.tag, str) and (part.text or "").strip() and _recovery_visible(part)
                   for part in node.iter())

    def labeled_row(row):
        label = row.find("th")
        return (label is not None and label.get("scope") == "row" and public_text(label)
                and any(public_text(cell) for cell in row.iterchildren("td")))

    if captions and not public_text(captions[0]):
        return False
    headers = rows[0].findall("th")
    if len(rows) == 1:
        # A separately titled bulletin with prose can have one key/value row.
        return (bulletin and [cell.tag for cell in rows[0]] == ["th", "td"]
                and headers[0].get("scope", "row") == "row" and all(public_text(cell) for cell in rows[0]))
    if len(headers) < 2:
        return labeled_row(rows[0]) and labeled_row(rows[1])
    if not _text(headers[0]) and _recovery_visible(headers[0]) and labeled_row(rows[1]):
        headers = headers[1:]  # Empty corner above a row label, not a missing column title.
    # A hidden column title retains a blank cell. Its presence must not
    # flatten verified public columns or shift their values to the left.
    return (all(h.get("scope", "col") in {"col", "colgroup"} for h in headers)
            and sum(public_text(h) for h in headers) >= min(2, len(headers))
            and any(public_text(cell) for row in rows[1:] if len(row) >= 2 for cell in row.iterchildren("td")))


def _table_notice_scope(root, region, title):
    # Short notices may have neither two prose paragraphs nor a head/title.
    # Only admit a single, self-contained notice with its own visible title.
    tables = region.xpath("./table|./div/table|./section/table")
    if len(tables) != 1:
        return None
    table = tables[0]
    body = table.getparent()
    declared = "articleBody" in body.get("itemprop", "").split()
    if body is not region and not (declared or _ARTICLE_BODY_CLASSES.intersection(body.get("class", "").split())):
        return None
    if not _notice_table(table) or len(root.xpath("//article")) > 1:
        return None
    headings = region.xpath(".//h1")
    if not headings:
        # Do not manufacture a heading from metadata.
        if not declared or not root.xpath("./head/title[normalize-space()]"):
            return None
    elif (len(headings) != 1 or not _recovery_visible(headings[0])
          or any(node.tag not in _HEADING_INLINE or not _recovery_visible(node)
                 for node in headings[0].iterdescendants() if isinstance(node.tag, str))
          or headings[0] not in table.xpath("preceding::h1") or not _heading_matches_title(headings[0], title)
          or (root.xpath("./head/title") and not _matches_document_heading(headings[0]))):
        return None
    # Keep the adjacent qualification even when it is just outside the
    # articleBody wrapper. Do not enlarge the selection into other panels.
    for container in {region, body}:
        if (container.text or "").strip():
            return None
        for block in container:
            tail = (block.tail or "").strip()
            if tail and (block not in (table, body) or not _NOTE_PREFIX.match(tail)):
                return None
            if block in (table, body) or not isinstance(block.tag, str) or not _body_visible(block):
                continue
            if (block.tag == "header" and headings and list(block) == headings
                    and _text(block) == _text(headings[0])):
                continue
            if block.tag == "h1":
                continue
            note = block.get("role") == "note" or _NOTE_PREFIX.match(_text(block))
            if container is not body and not (block.getprevious() is body and table.getnext() is None and note):
                return None
            if ((block.tag not in {"p", "small"} and not (block.tag == "div" and note))
                    or _notice_excluded(block)
                    or block.xpath(".//a|.//form|.//button|.//input|.//table")):
                return None
    return region


def _generic_body_scope(root, selected, title):
    """Find a bounded authored region from the supplied static HTML."""
    mains = _visible_body_nodes(root, "//main|//*[@role='main']")
    main = mains[0] if len(mains) == 1 else None
    if selected.tag == "article" and not _recovery_visible(selected):
        return None
    region = selected if selected.tag == "article" else main
    if region is not None or selected.tag == "body":
        notice = _table_notice_scope(root, region if region is not None else selected, title)
        if notice is not None:
            return notice
    if region is not None:
        declared = _visible_body_nodes(region, './/*[contains(concat(" ", normalize-space(@itemprop), " "),'
                                              ' " articleBody ")]')
        if len(declared) == 1:
            node = declared[0]
            # A marked body can use explicit line breaks instead of paragraphs.
            if node.xpath(".//p|.//br|.//blockquote") and _text(node):
                return node
        if main is not None and (region is main or main in selected.iterancestors()):
            if region is main:
                # Semantic sections carrying prose are stronger scope evidence than
                # an unlabelled div, including when sibling sections are card grids.
                sections = _visible_body_nodes(main, ".//section[@id][not(ancestor::article)]")
                if len(sections) >= 2 and main.xpath(".//h1"):
                    prose_sections = _visible_body_nodes(main, ".//section[not(ancestor::article)]")
                    if any(len(_visible_body_nodes(
                            section, ".//p[.//text()[not(ancestor::a) and normalize-space()]]",
                    )) >= 2 for section in prose_sections):
                        return main
            else:
                # A descriptive article may sit alongside structured record data.
                heading = _visible_body_nodes(main, f".//*[{_BODY_HEADING}]")
                tables = _visible_body_nodes(main, ".//table[not(ancestor::article)][.//th]")
                if heading and tables and len(main.xpath(".//article")) == 1:
                    return main
        entries = _visible_body_nodes(region, ".//*[" + _classes("entry-content") + "]")
        if len(entries) == 1 and _visible_body_nodes(entries[0], ".//blockquote[p]"):
            return entries[0]
        if region.tag == "article" and _visible_body_nodes(region, ".//dl[dt and dd]"):
            if _visible_body_nodes(region, ".//table[.//*[@rowspan or @colspan]]"):
                return region
        if region.tag == "article" and _visible_body_nodes(region, ".//blockquote[@cite][p]"):
            return region
        scope = _authored_document_scope(region, title)
        if scope is not None:
            return scope
    if region is None and selected.tag == "body":
        # The SPDX RDFa declaration distinguishes the public license text
        # from the hidden matching template even on a pre-landmark document.
        if (selected.get("typeof") == "spdx:License"
                and root.get("xmlns:spdx") in {"http://spdx.org/rdf/terms#", "https://spdx.org/rdf/terms#"}):
            texts = _visible_body_nodes(selected, './/*[@property="spdx:licenseText"][.//p or .//li]')
            if len(texts) == 1:
                container = texts[0].getparent()
                if container is not selected and container.xpath(".//h1|.//h2"):
                    return container
        # A legacy tabs view can explicitly display one record panel while its
        # sibling panels have display:none. Its own heading, prose, and table
        # identify a record; the tab controls themselves are navigation.
        panels = _visible_body_nodes(selected, './/div[@id and @style][.//p and .//table[.//th]]')
        for panel in panels:
            if (re.search(r"(?:^|;)\s*display\s*:\s*block\b", panel.get("style", ""), re.I)
                    and panel.xpath(f"./*[{_BODY_HEADING}]")
                    and panel.xpath("./ul/li/a[@href='#' and @onclick]")
                    and any(sibling.get("id") and _HEADING_HIDDEN_STYLE.search(sibling.get("style", ""))
                            for sibling in panel.itersiblings(tag=panel.tag))):
                return panel.getparent()
        return _authored_document_scope(selected, title)
    return None


_RECOVERY_TABLE_ROWS = "./tr|./thead/tr|./tbody/tr|./tfoot/tr"
_NON_DOCUMENT_PANEL = re.compile(
    r"(?<![a-z])(?:comments?|repl(?:y|ies)|reviews?|feedback|profile|account|menu|nav|related|"
    r"recommend(?:ed|ations?)?|carousel|search[-_]?results?)(?:$|[^a-z\d]|\d(?!\d\d))|댓글|답글|검색\s*결과", re.I,
)
_ACCOUNT_FIELD = re.compile(
    r"이름|성명|학번|전화번호|연락처|이메일|아이디|비밀번호|주민등록|생년월일|계좌번호|"
    r"\b(?:name|phone|password|e-?mail|account|username|student id|date of birth)\b", re.I,
)


def _panel_marker(node):
    if not node.attrib:
        return False
    markers = " ".join(node.get(key, "") for key in (
        "id", "class", "role", "itemprop", "itemtype", "name", "aria-label",
    ))
    return _NON_DOCUMENT_PANEL.search(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", markers))


def _other_panel(node):
    return (_panel_marker(node) or _notice_excluded(node)
            or node.get("role", "").lower() in {"textbox", "searchbox", "combobox", "button", "link"}
            or "contenteditable" in node.attrib or "onclick" in node.attrib)


def _document_blocks(region, *, bulletin=False, skip=None):
    # Work on the source tree before detaching anything. A control or a hidden
    # fragment *inside* a sentence cannot safely be deleted from its text.
    if (region.text or "").strip() or any((child.tail or "").strip() for child in region):
        return []
    blocks = []
    for block in region:
        if block is skip or not isinstance(block.tag, str) or not _recovery_visible(block):
            continue
        if bulletin and block.tag in {"input", "button", "label"}:
            continue
        if (bulletin and block.tag == "div" and block.find(".//input") is not None
                and not (block.text or "").strip()
                and all(child.tag in {"label", "input", "button"} and not (child.tail or "").strip()
                        for child in block.iterdescendants())):
            continue
        if block.tag in {"aside", "nav", "footer"} or (
                block.tag in {"div", "section", "article"} and _other_panel(block)):
            continue
        for node in block.iter():
            if not isinstance(node.tag, str):
                continue
            if (node.tag in {"form", "input", "button", "select", "textarea", "label", "fieldset"}
                    or (node is not block and node.tag == "article")
                    or (node.attrib and (_other_panel(node) or _disclosure_restricted(node)
                                         or _body_restricted(node, authored=True)
                                         or (_body_chrome(node) and node.tag != "script")))):
                return []
        blocks.append(block)
    return blocks


def _bulletin_blocks(form):
    # Some read-only bulletin templates name the entire form searchForm.
    # A title corroborated by head/title, substantial prose and one data grid
    # can stand on their own. Do not unwrap an arbitrary search panel.
    if (not _search_or_login_form(form) or _login_form(form) or _other_panel(form)
            or form.get("action") or "onsubmit" in form.attrib
            or form.xpath(".//form|.//textarea|.//select|.//fieldset|.//*[@contenteditable or @formaction]")
            or any(node.get("role", "").lower() in {"textbox", "searchbox", "combobox", "spinbutton"}
                   for node in form.xpath(".//*[@role]"))
            or any(node.get("type", "").lower() not in {"hidden", "search"}
                   and not (node.get("type", "text").lower() == "text"
                            and node.get("name", "").lower() in {"q", "query", "keyword", "searchkeyword"})
                   for node in form.iter("input"))
            or (form.get("id") and form.getroottree().xpath('//*[@form=$id]', id=form.get("id")))):
        return []
    blocks = _document_blocks(form, bulletin=True)
    if (not blocks or blocks[0].tag != "h1" or not _matches_document_heading(blocks[0])
            or re.search(r"검색|로그인|댓글|\b(?:search|login|sign in)\b", _text(blocks[0]), re.I)
            or any(block.tag not in {"p", "table", "blockquote"} for block in blocks[1:])):
        return []
    tables = [block for block in blocks if block.tag == "table"]
    if (len(tables) != 1 or not _notice_table(tables[0], bulletin=True)
            or any(_ACCOUNT_FIELD.search(_text(cell)) for cell in tables[0].iter("th"))):
        return []
    index = blocks.index(tables[0])
    leads = [block for block in blocks[1:index] if block.tag == "p"]
    if (leads and all(not p.xpath(".//a") and len(_form_visible_text(p)) >= 80 for p in leads)
            and all(block.get("role") == "note" or _NOTE_PREFIX.match(_text(block))
                    for block in blocks[index + 1:])):
        return blocks
    return []


def _prose_block(block):
    if block.tag == "p":
        text = block.xpath(".//text()[not(ancestor::a or ancestor::script) and normalize-space()]")
        return any(char.isalnum() for run in text for char in run)
    return (block.tag in {"section", "div"}
            and ("articleBody" in block.get("itemprop", "").split()
                 or _ARTICLE_BODY_CLASSES.intersection(block.get("class", "").split())
                 or (block.tag == "section" and block.xpath("./h2[not(.//a)]")))
            and any(_prose_block(p) for p in block.iterchildren("p")))


_DOCUMENT_TOOL = re.compile(r"공유|프린트|인쇄|(?:주소|링크|url)\s*복사|\b(?:share|print|copy (?:link|url))\b", re.I)
_ACCOUNT_PANEL = re.compile(
    r"(?:고객|회원|개인)\s*(?:정보|명|번호|아이디)|(?:customer|member|user|personal)[-_ ]?"
    r"(?:info|name|id|number|details)|로그인|\b(?:log ?in|sign in)\b", re.I,
)


def _account_marker(node):
    return _login_marker(node) or _ACCOUNT_PANEL.search(" ".join(
        node.get(key, "") for key in ("id", "class", "name", "aria-label", "itemprop", "itemtype")
    ))


def _document_tools_only(selected):
    # Never skip prose or an image outside the buttons, even if the region
    # calls itself a toolbar.
    buttons = list(selected.iter("button"))
    if (not 2 <= len(buttons) <= 12
            or any(node.tag not in {"button", "span", "i", "img", "ul", "ol", "li", "div"}
                   or "form" in node.attrib or "formaction" in node.attrib or _account_marker(node)
                   or _body_restricted(node, authored=True) or _disclosure_restricted(node)
                   for node in selected.iterdescendants())
            or selected.xpath(".//text()[normalize-space() and not(ancestor::button)]"
                              "|.//img[not(ancestor::button)]")):
        return False
    for button in buttons:
        label = " ".join([_text(button), button.get("title", ""), button.get("aria-label", ""),
                          *button.xpath(".//img/@alt")])
        if (button.get("type", "button").lower() != "button" or len(label) > 120
                or _ACCOUNT_PANEL.search(label) or not _DOCUMENT_TOOL.search(label)):
            return False
    return True


def _article_after_tools(main, selected):
    # Some templates label the page actions as an article, wrapping them
    # separately from the document. Consider only the sole other article.
    articles = main.xpath(".//article")
    if len(articles) != 2 or articles[0] is not selected:
        return None
    article = articles[1]
    if (not _record_visible(article) or not _record_visible(selected.getparent())
            or selected.get("role", "").lower() not in {"", "toolbar"}
            or _body_restricted(selected, authored=True) or _disclosure_restricted(selected)):
        return None
    for region in articles:
        if (_other_panel(region) or _account_marker(region)
                or any(node.tag not in {"html", "body", "main", "div", "section", "header"}
                       or _other_panel(node) or _account_marker(node) for node in region.iterancestors())):
            return None
    # An isolated hidden state form can accompany the tools. A sign-in
    # panel or a data-entry form in this main makes the scope uncertain.
    if (main.xpath('.//input[translate(@type,"HIDDEN","hidden")!="hidden"]|.//select|.//textarea')
            or any(_account_marker(form) or form.get("action") or _text(form)
                   or any(child.tag != "input" for child in form) for form in main.iter("form"))):
        return None
    # Require an intact, independently titled read-only document. Do not
    # stitch around a hidden condition, a form, a comment or a link card.
    blocks = _document_blocks(article)
    if not blocks or len(blocks) != len(article):
        return None
    allowed = _TABLE_ELEMENTS | _HEADING_INLINE | {
        "header", "section", "div", "img", "br", "p", "ol", "ul", "li", "blockquote",
    }
    if any((node.tag not in allowed and not _HEADING_TAG.fullmatch(node.tag))
           or (node.attrib and (_account_marker(node)
                                or node.get("role", "").lower() not in {"", "heading", "region", "note"}))
           for node in article.iterdescendants()):
        return None
    text = _text(article)
    if _ACCOUNT_FIELD.search(text) or _ACCOUNT_PANEL.search(text) or _NON_DOCUMENT_PANEL.search(text):
        return None
    heading = next((node for node in article.iterdescendants() if _HEADING_TAG.fullmatch(node.tag)), None)
    if heading is None or not _matches_document_heading(heading, allow_suffix=True):
        return None
    lead = heading.getnext()
    if lead is None or lead is not article.find(".//p") or len(_text(lead)) < 60:
        return None
    for link in article.iter("a"):
        # Omit only stand-alone booking actions, never an inline qualification.
        row = link.getparent()
        if (row.tag != "div" or len(row) != 2 or row[1] is not link or not _HEADING_TAG.fullmatch(row[0].tag)
                or not re.fullmatch(r"[가-힣 ]{0,40}(?:예약|신청)(?:하기)?|(?:reserve|book|apply)(?: now)?", _text(link), re.I)
                or any(node.tag not in _HEADING_INLINE for node in link.iterdescendants())
                or (row.text or "").strip() or (row[0].tail or "").strip() or (link.tail or "").strip()):
            return None
    return article, blocks


def _public_main_blocks(root, selected):
    """Recover only a self-contained public main or a parallel series of headed articles."""
    if selected.tag != "article" and selected.find(".//form") is None:
        return None
    mains = [node for node in root.xpath("//main|//*[@role='main']") if _recovery_visible(node)]
    if not mains and selected.tag == "body":
        mains = [selected]
    if len(mains) != 1:
        return None
    main, = mains
    if any(node.tag not in {"html", "body", "div", "section", "main"} or _other_panel(node)
           for node in (main, *main.iterancestors())):
        return None
    if selected.getparent() is main and len(main) == 1:
        return None
    if (selected.tag == "article" and main in selected.iterancestors() and selected.find(".//button") is not None
            and _document_tools_only(selected)):
        return _article_after_tools(main, selected)
    unavailable = selected.tag == "article" and (
        not _recovery_visible(selected) or any(_panel_marker(n) for n in (selected, *selected.iterancestors()))
        or not any(((node.text or "").strip() or node.tag in {"img", "math", "pre", "table"}
                    or any((child.tail or "").strip() for child in node)) and _recovery_visible(node)
                   for node in selected.iter() if isinstance(node.tag, str))
    )
    if selected.tag != "article" or unavailable:
        forms = main.findall("form")
        if (len(forms) == 1 and _recovery_visible(forms[0]) and not (main.text or "").strip()
                and all(not (child.tail or "").strip()
                        and (child is forms[0] or child is selected or not _recovery_visible(child)) for child in main)):
            blocks = _bulletin_blocks(forms[0])
            if blocks:
                return forms[0], blocks
        if selected.tag != "article":
            return None
    if not unavailable and (selected.getparent() is not main or len(main.findall("article")) < 2):
        return None
    blocks = _document_blocks(main, skip=selected if unavailable else None)
    if not blocks:
        return None
    articles = [block for block in blocks if block.tag == "article"]
    if not articles:
        if (any(_prose_block(block) for block in blocks)
                and all(block.tag in {"h1", "h2", "p", "table", "blockquote", "pre", "ol", "ul"}
                        or _prose_block(block) for block in blocks)):
            return main, blocks
        return None
    if (blocks != articles and not (blocks[0].tag == "h1" and blocks[1:] == articles)
            or not unavailable and len(articles) < 2):
        return None
    levels = set()
    for article in articles:
        headings = article.xpath("./h1|./h2|./h3")
        if (len(headings) != 1 or not _text(headings[0]) or headings[0].xpath(".//a")
                or (len(articles) > 1 and _matches_document_heading(headings[0]))
                or not any(_prose_block(block) for block in article)):
            return None
        levels.add(headings[0].tag)
    return (main, blocks) if len(levels) == 1 else None


def _ordered_document_scope(main):
    # A document can place authored, linked clauses in a wrapper separate from
    # the navigational article cards and notices. Look for repeated headings
    # followed by their own ordered lists of addressable clauses.
    matches = []
    for region in main.xpath(".//div[@id][h2 and p and count(h3) >= 2 and ol/li[@id]]"
                             "|.//section[@id][h2 and p and count(h3) >= 2 and ol/li[@id]]"):
        if not _recovery_visible(region) or not _recovery_visible(region.find("h2")):
            continue
        headings_with_clauses = set()
        heading = None
        for child in region:
            if not isinstance(child.tag, str) or not _recovery_visible(child):
                continue
            if _HEADING_TAG.fullmatch(child.tag):
                heading = child if child.tag == "h3" and _text(child) else None
            if heading is not None and child.tag == "ol" and any(
                    _recovery_visible(item) and _text(item) for item in child.xpath("./li[@id]")):
                headings_with_clauses.add(heading)
        if len(headings_with_clauses) >= 2:
            matches.append(region)
    return matches[0] if len(matches) == 1 else None


def _headed_tables_scope(body):
    # Legacy document exports often style the header cells as bold TDs. Keep
    # their original tags and preserve sibling heading/table order.
    matches = []
    for region in [body, *body.xpath("./div[count(table) >= 2]")]:
        tables = region.findall("table")
        if len(tables) < 2 or not _recovery_visible(region):
            continue
        heading = None
        headings_with_tables = set()
        for child in region:
            if not isinstance(child.tag, str) or not _recovery_visible(child):
                continue
            if _HEADING_TAG.fullmatch(child.tag) and _text(child):
                heading = child
            if child.tag != "table" or heading is None:
                continue
            rows = child.xpath(_RECOVERY_TABLE_ROWS)
            if len(rows) < 2 or not _recovery_visible(rows[0]):
                continue
            cells = rows[0].xpath("./th|./td")
            if len(cells) >= 2 and all(
                    _recovery_visible(cell) and _text(cell)
                    and (cell.tag == "th" or cell.xpath(".//b|.//strong")) for cell in cells):
                headings_with_tables.add(heading)
        if len(headings_with_tables) >= 2:
            matches.append(region)
    return matches[0] if len(matches) == 1 else None


def _intro_scope(root, selected, title):
    document_title = _SPACE.sub(" ", "".join(root.xpath("/html/head/title/text()"))).strip()
    if selected.tag != "article" or selected.xpath(".//p[normalize-space()]|.//section"):
        return None, None
    matches = []
    for region in root.xpath("//section[@id][not(ancestor::article or ancestor::section)]"):
        if selected in region.iterdescendants("article") or not _recovery_visible(region):
            continue
        headings = [node for node in region.xpath("./h1|./h2|./div/h1|./div/h2")
                    if _recovery_visible(node)]
        if len(headings) != 1:
            continue
        heading = headings[0]
        label = _text(heading)
        if not label or not any(re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", value, re.I)
                                for value in (title, document_title)):
            continue
        lead = heading.getnext()
        while lead is not None and not isinstance(lead.tag, str):
            lead = lead.getnext()
        if (lead is not None and lead.tag in {"p", "div"} and _recovery_visible(lead)
                and not lead.xpath(".//a|.//form|.//article|.//section|.//script")
                and len(_text(lead).split()) >= 8):
            matches.append((region, heading))
    return matches[0] if len(matches) == 1 else (None, None)


def _layout_record_form(main, dialog):
    """A viewer dialog can be the sole article inside a read-only detail page."""
    if (not (_body_identity_tokens(dialog) & {"dialog", "popup", "modal"}
             or dialog.get("role") in {"dialog", "alertdialog"})
            or dialog.find(".//button") is None or len(_text(dialog)) >= 300
            or main.xpath(".//article") != [dialog] or main.find(".//table") is not None):
        return False
    forms = list(main.iterancestors("form"))
    if len(forms) != 1:
        return False
    form, = forms
    # Permit hidden state and non-submitting viewer buttons. Even controls
    # outside main can make this a search, login or data-entry form.
    return not (
        _search_or_login_form(form) or "action" in form.attrib or "onsubmit" in form.attrib
        or form.get("method", "get").lower() not in {"get", "post"}
        or form.xpath('.//form|.//textarea|.//fieldset|.//*[@contenteditable or @formaction]'
                      '|.//select[@name or not(ancestor::nav)]|.//label[not(ancestor::nav)]'
                      '|.//input[translate(@type,"HIDDEN","hidden")!="hidden"]'
                      '|.//button[translate(@type,"BUTTON","button")!="button"]')
        or any(node.get("role", "").strip().lower() in {"textbox", "searchbox", "combobox", "spinbutton"}
               for node in form.xpath(".//*[@role]"))
        or (form.get("id") and main.getroottree().xpath('//*[@form=$id]', id=form.get("id")))
    )


def _record_paragraphs(prose):
    # A single text column may have a trailing viewer button. Do not join
    # adjacent columns or skip a qualification between paragraphs.
    after = prose.getnext()
    if (prose.tail or "").strip() or (after is not None and after.tag == "p"):
        return []
    if prose.tag == "p":
        return [prose]
    column = prose.find("div")
    if column is None:
        column = prose
    for wrapper in {prose, column}:
        if (wrapper.text or "").strip():
            return []
        for child in wrapper:
            if (child.tail or "").strip():
                return []
            if child is column or (wrapper is column and child.tag in {"p", "br"}):
                continue
            if child.tag != "button" or child.getnext() is not None:
                return []
    return [p for p in column.findall("p") if _text(p)]


class _RecoveredBody(NamedTuple):
    scope: lxml_html.HtmlElement | None = None
    mode: str | None = None
    intro_heading: lxml_html.HtmlElement | None = None
    record_title: str | None = None


def _layout_record_scope(main, selected):
    if not _layout_record_form(main, selected):
        return None
    # Require one definition group immediately followed by the description.
    # Its values corroborate the record identity, never become body prose.
    lists = main.xpath(".//dl")
    if not lists:
        return None
    fields = lists[-1]
    while fields.getnext() is None and fields.getparent() is not main:
        fields = fields.getparent()
    prose = fields.getnext()
    if (prose is None or prose.tag not in {"div", "section", "p"}
            or fields.tag not in {"dl", "ul", "section", "div"} or (fields.tail or "").strip()
            or fields.xpath("self::dl|.//dl") != lists or not _record_visible(fields)):
        return None
    inline = {"b", "br", "em", "i", "small", "span", "strong"}
    record = {}
    title_keys = set()
    for row in lists:
        if (any(parent.tag not in {"html", "body", "main", "form", "div", "section", "ul", "li"}
                for parent in row.iterancestors())
                or [child.tag for child in row] != ["dt", "dd"] * len(row.findall("dt"))):
            return None
        for value in row.findall("dd"):
            label = value.getprevious()
            key = _text(label)
            if key.casefold() in {"제목", "작품명", "자료명", "title"}:
                title_keys.add(key)
            if key in record:
                return None
            if (key and _text(value) and all(
                    _record_visible(node) and (node is field or node.tag in inline)
                    for field in (label, value) for node in field.iter())):
                record[key] = _text(value)
    values = set(record.values())

    headings = main.xpath(f".//*[{_BODY_HEADING}][not(ancestor::article)]")
    preceding = set(fields.xpath(f"preceding::*[{_BODY_HEADING}]"))
    if (len(values) < 3 or not headings or headings[0] not in preceding
            or any(h.tag <= headings[0].tag for h in headings[1:])):
        return None
    heading = headings[0]
    if len(_text(heading)) > 512:
        return None
    parts = {part.strip() for part in re.split(r"[|·/—–]", _text(heading))} & values
    if len(parts) < 2:
        return None
    # A quoted artist cannot stand in for an explicitly labelled work title.
    if title_keys:
        parts &= {record.get(key) for key in title_keys}
        if len(parts) != 1 or len(title_keys) != 1:
            return None

    paragraphs = _record_paragraphs(prose)
    if (not paragraphs or len(_text(paragraphs[0])) < 100
            or len(set(map(_text, paragraphs))) != len(paragraphs)):
        return None
    # A prefix of another work's title (including a numbered sequel) is insufficient.
    text = _text(paragraphs[0])
    quotes = ("〈〉", "《》", "「」", "『』", "“”", "‘’", '""', "''")
    # A subsection headed by another work can mention this one in comparison.
    for subheading in headings[1:]:
        if subheading in preceding:
            label = _text(subheading)
            if any(label.startswith(left) and label.endswith(right) and label[1:-1] not in parts
                   for left, right in quotes):
                return None
    if not any(len(part) > 1 and any(c.isalpha() for c in part) and left + part + right in text
               for part in parts for left, right in quotes):
        return None
    scope = lxml_html.Element("div")
    for block in [heading, *paragraphs]:
        if ((block.tail or "").strip()
                or any(parent.tag not in {"html", "body", "form", "main", "div", "section", "header"}
                       for parent in block.iterancestors())
                or any((node is not block and node.tag not in inline) or not _record_visible(node)
                       for node in block.iter())):
            return None
        copied = copy.deepcopy(block)
        copied.tail = None
        scope.append(copied)
    return _RecoveredBody(scope, "record", record_title=next(iter(parts)) if title_keys else None)


def _source_structure_scope(root, selected, title, *, intact_dom):
    if selected.tag == "body":
        return _RecoveredBody(_headed_tables_scope(selected), "tables")
    if selected.tag != "article":
        return _RecoveredBody()
    mains = [node for node in root.xpath("//main|//*[@role='main']") if _recovery_visible(node)]
    if len(mains) == 1 and mains[0] not in selected.iterancestors():
        return _RecoveredBody(_ordered_document_scope(mains[0]), "clauses")
    # A stylesheet removal may have erased a field or part of a qualification.
    if len(mains) == 1 and intact_dom:
        return _layout_record_scope(mains[0], selected) or _RecoveredBody()
    if not mains:
        region, heading = _intro_scope(root, selected, title)
        return _RecoveredBody(region, "intro", heading)
    return _RecoveredBody()


def _authored_form(node, total_text_length: int) -> bool:
    """Distinguish content wrappers from search/login controls before removal."""
    if total_text_length >= 1000 and _prose_size(node) >= .6 * total_text_length:
        return True  # One form around the whole page, as ASP.NET emits; its search box is only a part.
    if _search_or_login_form(node):
        return False
    if node.xpath(".//table|.//h1|.//h2|.//h3|.//h4"):
        return True
    if any(len(_form_visible_text(paragraph)) >= 100 for paragraph in node.xpath(".//p")):
        return True
    length = len(_form_visible_text(node))
    return length >= 80 and length >= .6 * total_text_length
