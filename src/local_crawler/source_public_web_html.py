"""Select verified public article and post units before density extraction."""

from __future__ import annotations

import copy
from typing import NamedTuple
from urllib.parse import urlsplit

from lxml import html


_VISIBLE_TEXT = ("//text()[not(ancestor::script or ancestor::style or ancestor::noscript"
                 " or ancestor::*[@hidden or @aria-hidden='true'])]")


class PageSelection(NamedTuple):
    content: html.HtmlElement
    adapter: str
    title: str | None = None
    limited_scope: str | None = None
    title_provenance: str | None = None


def _class(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def _one(elements):
    return elements[0] if len(elements) == 1 else None


def _text(node) -> str:
    return " ".join(node.text_content().split())


def _has_text(node, selector=".") -> bool:
    return any(text.strip() for text in node.xpath(selector + _VISIBLE_TEXT))


def _copy_unit(node):
    content = copy.deepcopy(node)
    content.tail = None
    return content


def _yonhap_article(root) -> PageSelection | None:
    articles = root.xpath('//article[@id="articleWrap"]')
    article = _one(articles)
    if article is not None:
        stories = article.xpath('./div[' + _class("story-news") + ']')
        story = _one(stories) if stories else article
        if story is not None:
            content = _copy_unit(story)
            # Keep the author credit and figure captions inside the story.
            # These publisher controls and ad slots are separate source units.
            chrome = " or ".join(_class(name) for name in (
                "keyword-zone", "empathy-zone", "comment-zone", "option-zone",
            ))
            for node in content.xpath('./aside[starts-with(@class,"aside-box")]'
                                      '|./div[' + chrome + ']|.//article[' + _class("story-summary") + ']'):
                node.drop_tree()
            paragraph = ".//p[not(ancestor::aside) and not(" + _class("txt-copyright") + ")]"
            if _has_text(content, paragraph):
                return PageSelection(content, "yonhap-news-article")
    summary = _one(root.xpath('//article[' + _class("story-summary") + ']'))
    if summary is not None and _has_text(summary):
        return PageSelection(_copy_unit(summary), "yonhap-news-summary", limited_scope="article_summary")
    if articles:
        return PageSelection(html.Element("article"), "yonhap-news-article", limited_scope="suspect_text_extraction")
    return None


def _gallery_post(root) -> PageSelection:
    view = _one(root.xpath('//div[' + _class("view_content_wrap") + ']'))
    content = html.Element("section")
    if view is not None:
        body = _one(view.xpath('.//div[' + _class("write_div") + ']'))
        heading = _one(view.xpath('./header//h3[' + _class("title") + ']'))
        if body is not None and heading is not None:
            subjects = heading.xpath('./span[' + _class("title_subject") + ']')
            subject = _one(subjects) if subjects else heading
            if subject is not None and _has_text(subject) and _has_text(body):
                post_heading = _copy_unit(subject)
                post_heading.tag = heading.tag
                content.append(post_heading)
                content.append(_copy_unit(body))
                title_provenance = "div.view_content_wrap h3.title"
                if subject is not heading:
                    title_provenance += " > span.title_subject"
                return PageSelection(content, "dcinside-gallery-post", title=_text(subject),
                                     title_provenance=title_provenance)
    return PageSelection(content, "dcinside-gallery-post", limited_scope="suspect_text_extraction")


def select_public_web_html(root, url: str) -> PageSelection | None:
    address = urlsplit(url)
    host = address.hostname
    path = address.path
    if host in {"yna.co.kr", "www.yna.co.kr"} and path.startswith("/view/"):
        return _yonhap_article(root)
    if host == "gall.dcinside.com" and path.rstrip("/") in {"/board/view", "/mgallery/board/view"}:
        return _gallery_post(root)
    if host in {"biographycompass.com", "www.biographycompass.com"} and path.startswith("/history/"):
        article = _one(root.xpath('//article[' + _class("history-article") + ']'))
        if article is not None:
            return PageSelection(_copy_unit(article), "biography-compass-history")
    return None
