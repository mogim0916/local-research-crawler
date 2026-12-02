"""Select observed complete article markup for scholarly HTML formats."""

from __future__ import annotations

import copy
import re
from urllib.parse import parse_qs, urlsplit

from lxml import html


def _cl(name):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _frontiers(root, source):
    path = re.fullmatch(r"/journals/[a-z0-9-]+/articles/(10\.3389/[a-z0-9.]+)/full/?", source.path)
    if path is None or source.query:
        return None
    dois = root.xpath('//head/meta[@name="citation_doi"]/@content')
    canonicals = root.xpath('//head/link[@rel="canonical"]/@href')
    if dois != [path[1]] or len(canonicals) != 1:
        return None
    try:
        canonical = urlsplit(canonicals[0])
    except ValueError:
        return None
    if (canonical.netloc != source.netloc or canonical.path.rstrip("/") != source.path.rstrip("/")
            or canonical.scheme != source.scheme or canonical.query):
        return None
    articles = root.xpath(
        '//main[' + _cl("ArticleDetailsV4__main") + ']'
        '/div[' + _cl("ArticleDetailsV4__main__content") + ']'
        '/div[' + _cl("ArticleContent") + ']'
    )
    if len(articles) != 1:
        return None
    article = articles[0]
    introductions = article.xpath('./div[@id="s1" or @id="S1"][./h2 and ./p]')
    later_sections = article.xpath(
        './div[starts-with(@id,"s") or starts-with(@id,"S")][./h2 and ./p]',
    )
    sections = [node for node in later_sections if re.fullmatch(r"[sS][1-9][0-9]*", node.get("id"))]
    if len(introductions) != 1 or len(sections) < 2 or sections[0] is not introductions[0]:
        return None
    content = copy.deepcopy(article)
    # The trailing citation/metadata card and its Crossmark control are separate
    # from the authored sections, statements and bibliography.
    for node in content.xpath('./div[' + _cl("Summary") + ']'):
        node.drop_tree()
    # Figure enlargement is a button. Its picture and caption are authored
    # content and must survive the normal removal of interactive controls.
    for button in content.xpath('.//button[' + _cl("ArticleFigure__figureButton") + '][./figure]'):
        button.drop_tag()
    # Markdown emphasis around standalone punctuation can expose literal
    # asterisks when adjacent to a citation name.
    for node in content.xpath(".//b|.//strong"):
        if node.text_content().strip() in {"(", ")"}:
            node.drop_tag()
    # The browser lays citation names out as separate styled spans. Preserve
    # that separation when the styling is absent from Markdown.
    for node in content.xpath('.//*[' + _cl("References__surname") + ' or '
                              + _cl("References__name") + ']'):
        if node.getnext() is not None and not node.tail:
            node.tail = " "
    for node in content.xpath('.//*[' + _cl("References__source") + ']'):
        previous = node.getprevious()
        parent = node.getparent()
        if previous is not None and previous.tail and not previous.tail[-1].isspace():
            previous.tail += " "
        elif previous is None and parent.text and not parent.text[-1].isspace():
            parent.text += " "
        if node.tail and not node.tail[0].isspace():
            node.tail = " " + node.tail
    return content, "frontiers-article-v4", content


def select_scholarly_html(root, url):
    source = urlsplit(url)
    if source.hostname == "www.frontiersin.org":
        return _frontiers(root, source)
    if source.hostname == "philosophymindscience.org" and re.fullmatch(
        r"/index\.php/phimisci/article/download/[0-9]+/[0-9]+", source.path,
    ):
        bodies = root.xpath("//body")
        article_bodies = root.xpath(
            '//body/div[contains(concat(" ", normalize-space(@class), " "), " article-body ")][.//p]',
        )
        entries = root.xpath(
            '//body/div[contains(concat(" ", normalize-space(@class), " "), " article-body ")]'
            '//*[@id="refs"]//div[contains(concat(" ", normalize-space(@class), " "), " csl-entry ")]',
        )
        if len(bodies) == len(article_bodies) == 1 and entries:
            return copy.deepcopy(bodies[0]), "phimisci-html-galley", bodies[0]

    if source.hostname in {"j-kagedu.or.kr", "www.j-kagedu.or.kr"} and source.path == "/journal/view.php":
        number = parse_qs(source.query).get("number", [])
        if len(number) == 1 and re.fullmatch(r"[0-9]+", number[0]):
            regions = root.xpath(
                '//*[@id="include_journal"]/div[@id="article-front" or @id="article-body" or @id="article-back"]',
            )
            if [node.get("id") for node in regions] == ["article-front", "article-body", "article-back"] and (
                regions[1].xpath(".//p") and regions[2].xpath(
                    './/*[contains(concat(" ", normalize-space(@class), " "), " ref-list ")]',
                )
            ):
                container = html.Element("section")
                for region in regions:
                    container.append(copy.deepcopy(region))
                return container, "kagedu-journal-article", container
    return None
