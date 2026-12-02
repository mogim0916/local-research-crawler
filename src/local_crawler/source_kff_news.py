"""Select KFF Health News article markup from the observed modern template."""

from __future__ import annotations

import copy
import re
from urllib.parse import urljoin, urlsplit

from lxml import html


_HOSTS = {"kffhealthnews.org", "www.kffhealthnews.org"}
_ARTICLE_PATH = re.compile(r"/([a-z0-9]+(?:-[a-z0-9]+)*)/[a-z0-9]+(?:-[a-z0-9]+)*/?")
_NON_ARTICLE_SECTIONS = {
    "author", "category", "feed", "page", "podcast-series", "republish", "series",
    "state", "stories", "tag", "topics", "wp-admin", "wp-content", "wp-json",
}
_HERO = "wp-block-kff-shared-article-hero"
_BODY = "wp-block-kff-news-modern-news-content-container"
_PARTNER = "wp-block-kff-shared-partner"
_CHROME = {
    "wp-block-kff-shared-newsletter", "wp-block-kff-shared-sidebar",
    "wp-block-kff-shared-promo-container",
}
_DOCUMENTCLOUD_DOCUMENT = re.compile(r"/documents/[0-9]+(?:-[a-zA-Z0-9-]+)?/?")
_REPUBLISH = re.compile(r"""\s*window\.location\.href\s*=\s*(['"])([^'"]+)\1\s*;?\s*""")


def _class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _text(node) -> str:
    return " ".join(node.text_content().split())


def _scoped_url_path(raw: str, base: str, *, allow_query: bool = False) -> str | None:
    """Read a publisher URL as a path without following a link or running JS."""
    try:
        target = urlsplit(urljoin(base, raw))
        if (target.scheme == "https" and target.hostname in _HOSTS
                and target.username is None and target.password is None and target.port in {None, 443}
                and (allow_query or not (target.query or target.fragment))):
            return target.path.removesuffix("/")
    except ValueError:
        pass
    return None


def _republish_observations(hero, body, url: str, article_path: str) -> dict:
    expected = "/republish" + article_path
    buttons = []
    for button in hero.xpath('.//button[@id="cc-btn" and @onclick]'):
        onclick = button.get("onclick")
        match = _REPUBLISH.fullmatch(onclick)
        if match and _scoped_url_path(match[2], url) == expected:
            buttons.append({"label": _text(button), "href": match[2]})
    partners = []
    for note in body.xpath('.//*[' + _class(_PARTNER) + ']//p[' + _class(_PARTNER + "__content") + ']'):
        links = [{"label": _text(link), "href": link.get("href")}
                 for link in note.xpath(".//a[@href]")]
        partners.append({
            "text": _text(note),
            "links": links,
            "same_article_republish_hrefs": [
                link["href"] for link in links if _scoped_url_path(link["href"], url) == expected
            ],
        })
    return {"hero_buttons": buttons, "partner_notes": partners}


def _hero_figure(hero):
    images = hero.xpath('.//img[' + _class(_HERO + "__featured-image") + ' and @src]')
    if len(images) != 1:
        return None
    figure = html.Element("figure")
    figure.append(copy.deepcopy(images[0]))
    captions = hero.xpath('.//*[' + _class(_HERO + "__image-caption") + ']')
    if len(captions) == 1 and _text(captions[0]):
        caption = copy.deepcopy(captions[0])
        caption.tag = "figcaption"
        figure.append(caption)
    return figure


def is_kff_documentcloud_embed(raw: str) -> bool:
    """Identify the article's observed DocumentCloud iframe URL without fetching it."""
    if not raw or any(character.isspace() for character in raw):
        return False
    try:
        target = urlsplit(raw)
        return (target.scheme == "https" and target.netloc.lower() == "embed.documentcloud.org"
                and _DOCUMENTCLOUD_DOCUMENT.fullmatch(target.path) is not None)
    except ValueError:
        return False


def _join_adjacent_strong(paragraph) -> None:
    # Attribute-free tags with no intervening text are one bold run. Leaving
    # both tag boundaries creates four adjacent Markdown emphasis delimiters.
    for current in list(paragraph):
        previous = current.getprevious()
        if (current.tag != "strong" or current.attrib or previous is None
                or previous.tag != "strong" or previous.attrib or previous.tail):
            continue
        if len(previous):
            last = previous[-1]
            last.tail = (last.tail or "") + (current.text or "")
        else:
            previous.text = (previous.text or "") + (current.text or "")
        previous.extend(list(current))
        previous.tail = current.tail
        paragraph.remove(current)


def _distinct_texts(nodes) -> list[str]:
    return list(dict.fromkeys(filter(None, map(_text, nodes))))


def select_kff_news(root, url: str):
    """Return a Markdown-ready body copy and separately observed article metadata.

    The route, canonical, article markers, hero and body must agree. Republishing
    controls and partnership credits are source observations. This function
    makes no decision about acquisition eligibility, rights or publisher origin.
    """
    article_path = _scoped_url_path(url, url, allow_query=True)
    match = _ARTICLE_PATH.fullmatch(article_path or "")
    if not match or match[1] in _NON_ARTICLE_SECTIONS:
        return None
    canonicals = root.xpath('//head/link['
                            'contains(concat(" ", normalize-space(@rel), " "), " canonical ")'
                            ']/@href')
    if (len(canonicals) != 1 or _scoped_url_path(canonicals[0], url) != article_path
            or root.xpath('//head/meta[@property="og:type"]/@content') != ["article"]):
        return None
    mains = root.xpath('//body[' + _class("single-post") + ']/main[@id="main"]')
    if len(mains) != 1:
        return None
    bodies = mains[0].xpath('./div[' + _class("site-container") + ']/div[' + _class(_BODY) + ']')
    if len(bodies) != 1:
        return None
    body = bodies[0]
    heroes = body.getparent().xpath('./div[' + _class(_HERO) + ']')
    if len(heroes) != 1:
        return None
    hero = heroes[0]
    titles = _distinct_texts(hero.xpath('.//h1[' + _class(_HERO + "__title") + ']'))
    if len(titles) != 1:
        return None

    content = copy.deepcopy(body)
    for node in content.xpath(".//*"):
        if (node.tag in {"script", "style", "template", "form", "button", "nav"}
                or _CHROME.intersection(node.get("class", "").split())):
            node.drop_tree()
    if not any(_text(node) for node in content.xpath(".//p|.//blockquote|.//li")):
        return None
    for paragraph in content.xpath(".//p"):
        _join_adjacent_strong(paragraph)
    figure = _hero_figure(hero)
    if figure is not None:
        content.insert(0, figure)

    bylines = hero.xpath('.//*[' + _class(_HERO + "__byline-section") + ']//*['
                         + _class(_HERO + "__author") + ']')
    raw_bylines = _distinct_texts(bylines)
    credits = []
    for node in bylines:
        credits.extend(_distinct_texts(node.xpath(".//a")) or [re.sub(r"^By(?:\s+|$)", "", _text(node))])
    dates = _distinct_texts(hero.xpath('.//*[' + _class(_HERO + "__date") + ']'))
    subheadlines = _distinct_texts(hero.xpath('.//p[' + _class(_HERO + "__subheadline") + ']'))
    return content, {
        "observed_title": titles[0],
        "title_provenance": f"h1.{_HERO}__title",
        "visible_authors": list(dict.fromkeys(filter(None, credits))),
        "author_provenance": {"source": f".{_HERO}__author", "raw": raw_bylines} if raw_bylines else None,
        "visible_subheadlines": subheadlines,
        "visible_publication_date_observations": [
            {"source": f".{_HERO}__date", "raw": raw} for raw in dates
        ],
        "republish_observations": _republish_observations(hero, body, url, article_path),
    }
