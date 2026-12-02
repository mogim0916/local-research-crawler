"""Select an identity-matched Public Domain Review essay and its visible date."""

from __future__ import annotations

import copy
import re
from datetime import date
from urllib.parse import urlsplit

from lxml import html


_HOSTS = {"publicdomainreview.org", "www.publicdomainreview.org"}
_ESSAY = re.compile(r"/essay/[a-z0-9]+(?:-[a-z0-9]+)*/?")
_MONTHS = {name: month for month, name in enumerate((
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
), 1)}
_DATE = re.compile(r"([A-Z][a-z]+) ([0-9]{1,2}), ([0-9]{4})")


def _class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _shown(node) -> bool:
    return not any(
        parent.get("hidden") is not None or parent.get("aria-hidden", "").lower() == "true"
        for parent in (node, *node.iterancestors())
    )


def _essay_path(raw: str, *, tracking_allowed: bool = False) -> str | None:
    try:
        url = urlsplit(raw)
        if (url.scheme == "https" and url.hostname in _HOSTS
                and url.netloc.lower() == url.hostname and _ESSAY.fullmatch(url.path)
                and (tracking_allowed or not (url.query or url.fragment))):
            return url.path.removesuffix("/")
    except ValueError:
        pass
    return None


def select_essay_view(root, url: str):
    path = _essay_path(url, tracking_allowed=True)
    if path is None:
        return None
    identities = root.xpath('//head/meta[@property="og:url"]/@content')
    if len(identities) != 1 or _essay_path(identities[0]) != path:
        return None
    views = root.xpath('//div[@role="main" and ' + _class("essay-view") + ']')
    if len(views) != 1 or not _shown(views[0]):
        return None
    view = views[0]
    titles = view.xpath('./div[' + _class("essay-header") + ']/h1[normalize-space()]')
    bodies = view.xpath('./div[' + _class("essay-body") + ']/div[' + _class("essay__content") + ']')
    if (len(titles) == len(bodies) == 1 and _shown(titles[0]) and _shown(bodies[0])
            and bodies[0].xpath(".//p[normalize-space()]")):
        return view
    return None


def essay_publication_observations(view) -> list[dict]:
    dates = view.xpath(
        './div[' + _class("essay-intro") + ']/p[' + _class("date") + ']'
        '[preceding-sibling::*[1][self::p and ' + _class("small-metadata-headline") + ']'
        '[normalize-space()="Published"]]'
    )
    observations = []
    for node in dates:
        label = node.xpath("preceding-sibling::*[1]")[0]
        if not _shown(node) or not _shown(label):
            continue
        raw = " ".join(node.text_content().split())[:200]
        match = _DATE.fullmatch(raw)
        value = None
        if match and match[1] in _MONTHS:
            try:
                value = date(int(match[3]), _MONTHS[match[1]], int(match[2])).isoformat()
            except ValueError:
                pass
        observations.append({
            "value": value, "raw": raw, "source": "primary-article:visible-published-date",
            "precision": "day" if value else None, "valid": value is not None,
            "scope": "Public Domain Review .essay-view > .essay-intro p.date",
            "path": node.getroottree().getpath(node),
        })
    return observations


def prepare_essay_body(view):
    """Render article sections and pair each observed single image with its caption."""
    content = html.Element("section")
    retained = {"essay-header", "essay-intro", "essay-body", "essay-footer", "essay-license"}
    for child in view:
        if retained.intersection(child.get("class", "").split()) and _shown(child):
            content.append(copy.deepcopy(child))
    for node in content.xpath('.//a[' + _class("essay__anchor-link") + ']'):
        node.drop_tree()
    for wrapper in content.xpath('.//div[' + _class("essay__image") + ']'):
        center = wrapper.xpath('./div[' + _class("essay__center-content") + ']')
        if len(center) != 1:
            continue
        images = center[0].xpath('./div[' + _class("essay__image__image") + ']//img')
        captions = center[0].xpath('./div[' + _class("essay__image__caption") + ']')
        if len(images) == 1 and len(captions) <= 1:
            wrapper.tag = "figure"
            if captions:
                captions[0].tag = "figcaption"
    return content
