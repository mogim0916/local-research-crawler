"""Select SAPIENS' visible article and its explicitly displayed metadata.

The site renders a background article index beside the active article overlay.
Its image captions use a footer element inside each figure. Keep those source
captions while excluding the background index, author avatar/bio and controls.
"""

from __future__ import annotations

import copy
import json
import re
from urllib.parse import urljoin, urlsplit

from lxml import html


_SPACE = re.compile(r"\s+")
_ARTICLE_TYPES = {"Article", "NewsArticle", "BlogPosting", "ScholarlyArticle"}
_COLUMN_PATH = re.compile(r"/[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*/?")
_NON_ARTICLE_PATHS = {"authors", "about", "all-articles", "contact", "search", "team", "series"}


def _class(name: str) -> str:
    return f"contains(concat(' ',normalize-space(@class),' '),' {name} ')"


def _text(node) -> str:
    return _SPACE.sub(" ", "".join(node.itertext())).strip() if node is not None else ""


def _unique(values):
    return list(dict.fromkeys(value for value in values if value))


def _metadata_authors(root) -> tuple[list[str], list[dict]]:
    """Keep conflicting source metadata separately from the visible byline."""
    observations = []
    keys = {"author", "article:author", "citation_author", "dc.creator"}
    for node in root.xpath("//head/meta[@content]"):
        key = (node.get("name") or node.get("property") or "").lower()
        value = _SPACE.sub(" ", node.get("content", "")).strip()
        if key in keys and value:
            observations.append({"name": value[:500], "source": "meta:" + key})
    for script in root.xpath('//script[@type="application/ld+json"]')[:20]:
        raw = script.text or ""
        if len(raw) > 256_000:
            continue
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        pending = [(data, 0)]
        checked = 0
        while pending and checked < 200:
            node, depth = pending.pop(0)
            checked += 1
            if depth > 6:
                continue
            if isinstance(node, list):
                pending.extend((item, depth + 1) for item in node[:100])
            elif isinstance(node, dict):
                types = node.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if isinstance(types, list) and any(kind in _ARTICLE_TYPES for kind in types if isinstance(kind, str)):
                    authors = node.get("author", [])
                    authors = authors if isinstance(authors, list) else [authors]
                    for author in authors[:50]:
                        value = author.get("name") if isinstance(author, dict) else author
                        if isinstance(value, str) and value.strip():
                            observations.append({"name": _SPACE.sub(" ", value).strip()[:500],
                                                 "source": "json-ld:Article.author.name"})
                # Inspect page/graph containers, not publisher/editor biographies.
                for key in ("@graph", "mainEntity", "mainEntityOfPage"):
                    if isinstance(node.get(key), (dict, list)):
                        pending.append((node[key], depth + 1))
    observations = observations[:100]
    return _unique(item["name"] for item in observations)[:50], observations


def _column_parts(root, candidate, url):
    headers = candidate.xpath('./*[' + _class("p-header-column") + ']')
    bylines = candidate.xpath('./*[' + _class("m-author-bio-header") + ']')
    modules = candidate.xpath('./*[' + _class("c-modules") + ']')
    if len(headers) != 1 or len(bylines) != 1 or len(modules) != 1:
        return None
    header, byline, body = headers[0], bylines[0], modules[0]
    if any(node.get("hidden") is not None or node.get("aria-hidden", "").lower() == "true"
           for node in (candidate, header, byline, body)):
        return None
    titles = header.xpath('.//h1[' + _class("p-header-column__title") + ']')
    genres = header.xpath('.//*[' + _class("c-article-tax") + ']/a[not(' + _class("c-article-tax__kicker") + ')]')
    if len(titles) != 1 or not _text(titles[0]) or [_text(node) for node in genres] != ["Column"]:
        return None
    if not any(_text(node) for node in body.xpath('.//p[not(ancestor::figure)]')):
        return None
    # The overlay can appear beside a list. Require the captured URL and its
    # canonical document identity to agree before using the column body.
    canonicals = root.xpath('//head/link[@rel="canonical"]/@href')
    if len(canonicals) != 1:
        return None
    try:
        source = urlsplit(url)
        canonical = urlsplit(urljoin(url, canonicals[0]))
        if (source.scheme != "https" or source.netloc.lower() != source.hostname
                or not _COLUMN_PATH.fullmatch(source.path) or canonical.scheme != "https"
                or canonical.hostname not in {"sapiens.org", "www.sapiens.org"}
                or canonical.netloc.lower() != canonical.hostname or canonical.query or canonical.fragment
                or canonical.path.removesuffix("/") != source.path.removesuffix("/")):
            return None
    except ValueError:
        return None
    return header, titles[0], byline, body


def select_sapiens(root, url: str):
    """Return ``(content_copy, metadata)`` for one visibly identified article.

    Unknown/missing authors, genre and series remain empty. Explicit metadata
    authors are evidence for conflict reporting, never substitutes for a visible
    byline. The returned source copy does not contain downloaded image pixels.
    """
    source = urlsplit(url)
    parts = [part for part in source.path.split("/") if part]
    if (source.hostname not in {"sapiens.org", "www.sapiens.org"} or len(parts) < 2
            or parts[0] in _NON_ARTICLE_PATHS):
        return None
    candidates = root.xpath('//*[' + _class("c-article-content") + ' and @data-article-content]')
    candidates = [node for node in candidates
                  if not any(ancestor.get("aria-hidden", "").lower() == "true"
                             for ancestor in [node, *node.iterancestors()])]
    qualified = []
    for candidate in candidates:
        headers = candidate.xpath('./*[' + _class("p-header-article") + ']')
        if headers:
            titles = headers[0].xpath('.//h1[' + _class("p-header-article__title") + ']')
            if titles and _text(titles[0]):
                qualified.append((candidate, headers[0], titles[0], headers[0], None))
        else:
            column = _column_parts(root, candidate, url)
            if column is not None:
                qualified.append((candidate, *column))
    if len(qualified) != 1:
        return None
    article, header, title, byline_scope, column_body = qualified[0]
    authors = _unique(_text(node) for node in byline_scope.xpath('.//*[' + _class("c-article-author") + ']//a'))[:50]
    bylines = byline_scope.xpath('.//*[' + _class("c-article-author") + ']')
    header_class = "p-header-column" if column_body is not None else "p-header-article"
    byline_class = "m-author-bio-header" if column_body is not None else header_class
    raw_byline = " ".join(_text(node) for node in bylines)
    metadata_authors, observations = _metadata_authors(root)
    conflict = bool(authors and metadata_authors and
                    {name.casefold() for name in authors} != {name.casefold() for name in metadata_authors})
    genres = header.xpath('.//*[' + _class("c-article-tax") + ']//a[not(' + _class("c-article-tax__kicker") + ')]')
    genre = _text(genres[0]) if genres else None
    series_names = _unique(_text(node) for node in header.xpath('.//*[' + _class("c-article-tax__kicker") + ']'))
    series = series_names[0] if series_names else None

    if column_body is not None:
        content = html.Element("section")
        content.append(copy.deepcopy(header))
        content.append(copy.deepcopy(column_body))
    else:
        content = copy.deepcopy(article)
    excluded_classes = {"c-article-notifications", "c-article-sticky-buttons", "m-authors",
                        "m-related-articles", "c-related-articles", "c-pop-up", "c-share-buttons"}
    for node in list(content.iterdescendants()):
        if excluded_classes.intersection(node.get("class", "").split()):
            if node.getparent() is not None:
                node.drop_tree()
    for figure in content.xpath(".//figure"):
        for footer in figure.xpath('./footer[' + _class("c-image-video__footer") + ']'):
            # These are figure captions/credits, not the site's footer. The
            # extractor can now preserve and associate them with their image.
            footer.tag = "figcaption"
    metadata = {
        "visible_authors": authors,
        "author_provenance": {"source": "visible SAPIENS article byline",
                              "selector": f".{byline_class} .c-article-author a", "raw": raw_byline}
        if authors else None,
        "metadata_authors": metadata_authors, "metadata_author_observations": observations,
        "author_metadata_conflict": conflict,
        "content_genre": genre or None,
        "genre_provenance": {"source": "visible SAPIENS article header taxonomy",
                             "selector": f".{header_class} .c-article-tax a:not(.c-article-tax__kicker)",
                             "raw": genre} if genre else None,
        "series": series, "series_entries": series_names,
        "series_provenance": {"source": "visible SAPIENS article header series",
                              "selector": f".{header_class} .c-article-tax__kicker",
                              "raw": series_names} if series_names else None,
        "observed_title": _text(title),
        "title_provenance": f".{header_class} h1.{header_class}__title",
    }
    return content, metadata
