"""Select the observed Springer and Nature complete article template."""

from __future__ import annotations

import copy
import re
from urllib.parse import parse_qs, urlsplit

from lxml import html


def _cl(name):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


_MAIN = '//main[@data-track-component="article body"]'
_BODY = '/div[' + _cl("c-article-body") + ']'
_FIGURE = './/div[@data-test="figure" and ' + _cl("c-article-section__figure") + ']/figure'
_CAPTION_TEXT = (
    './figcaption|./p|./div[' + _cl("c-article-section__figure-content") + ']'
    '/div[' + _cl("c-article-section__figure-description") + ']/p'
)


def _matches_article(root, source, expected_doi):
    links = root.xpath('//head/link[@rel="canonical"]/@href')
    if len(links) != 1:
        return False
    try:
        canonical = urlsplit(links[0])
    except ValueError:
        return False
    sources_match = (source.scheme == canonical.scheme == "https" and source.netloc == canonical.netloc
                     and source.path == canonical.path and not canonical.query)
    metadata = root.xpath('//head/meta[@name="citation_doi"]/@content')
    return sources_match and len(metadata) == 1 and expected_doi(metadata[0])


def figure_caption_nodes(figure):
    parent = figure.getparent()
    if (parent is not None and parent.get("data-test") == "figure"
            and "c-article-section__figure" in parent.get("class", "").split()):
        return figure.xpath(_CAPTION_TEXT)
    return figure.xpath(".//figcaption")


def _listed_notes(body):
    notes = body.xpath('.//div[@id="notes-content"]/ol[' + _cl("c-article-footnote--listed") + ']')
    if len(notes) != 1:
        return []
    items = notes[0].xpath('./li[' + _cl("c-article-footnote--listed__item") + ']')
    if len(items) != len(notes[0]) or not all(
            item.get("id") == f"Fn{position}" and item.get("data-counter") == f"{position}."
            and item.xpath('./div[' + _cl("c-article-footnote--listed__content") + ']/p')
            for position, item in enumerate(items, 1)):
        return []
    return items


def _retain_note_targets(body, items):
    targets = set()
    for item in items:
        target = item.get("id")
        paragraph = item.xpath(".//p")[0]
        anchor = html.Element("a", id=target, attrib={"data-local-footnote-target": "true"})
        anchor.tail, paragraph.text = paragraph.text, None
        paragraph.insert(0, anchor)
        targets.add("#" + target)
    for anchor in body.xpath('.//a[starts-with(@href, "#Fn")]'):
        if anchor.get("href") in targets:
            anchor.set("data-local-footnote-call", "true")


def select_springer_html(root, url):
    source = urlsplit(url)
    if source.hostname == "link.springer.com" and not source.query:
        match = re.fullmatch(r"/article/(10\.(?:1007|1186)/[a-z0-9.-]+)", source.path)
        if match is None or not _matches_article(root, source, lambda doi: doi == match[1]):
            return None
        bodies = root.xpath(_MAIN + _BODY + '[@data-article-body="true"]')
    elif source.hostname == "www.nature.com":
        args = parse_qs(source.query)
        if source.query and (set(args) != {"error", "code"} or args["error"] != ["cookies_not_supported"]
                             or len(args["code"]) != 1):
            return None
        match = re.fullmatch(r"/articles/([a-z0-9.-]+)", source.path)
        if match is None or not _matches_article(
                root, source, lambda doi: doi in {f"10.1038/{match[1]}", f"10.1057/{match[1]}"}):
            return None
        bodies = root.xpath(_MAIN + '/article' + _BODY)
    else:
        return None
    if len(bodies) != 1:
        return None
    body = bodies[0]
    main = body.xpath('./div[' + _cl("main-content") + '][./section//p]')
    if len(main) != 1 or not (main[0].xpath(_FIGURE) or _listed_notes(body)):
        return None
    content = copy.deepcopy(body)
    # Exclude recommendation widgets and author profile cards while keeping
    # every authored section, including notes, figures and bibliography.
    for item in content.xpath('./section[@aria-labelledby="inline-recommendations" or '
                              '@aria-labelledby="content-related-subjects"]'
                              '|./div[@data-test="article-recommendations" or @id="researcher-profile-container"]'):
        item.drop_tree()
    # Reference tooltips can include line breaks and unescaped quotation marks
    # from a complete citation. Keep the visible call and destination.
    for citation in content.xpath('.//a[@data-test="citation-ref"][@title]'):
        del citation.attrib["title"]
    _retain_note_targets(content, _listed_notes(content))
    # Downloads may sit in the article header, outside the authored column.
    resource_root = next(body.iterancestors("article"), body)
    return content, "springer-nature-full-article", resource_root
