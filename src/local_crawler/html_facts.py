"""Page metadata, robots directives and link collection."""

from __future__ import annotations

import copy
import json
import re
from datetime import date, datetime

from .html_dom import _SPACE, _text
from .html_visibility import _record_visible
from .network import ROBOT_AGENT
from .scholarly import canonical_doi

MAX_VALUE_CHARS = 2000
MAX_DIRECTIVES = 32
_DIRECTIVE = re.compile(r"[a-z][a-z_-]{0,39}")
_VALUED_DIRECTIVES = {"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"}


def robots_directives(values: list[str], *, header: bool = False, for_quote: bool = False) -> set[str]:
    """Directives of meta robots contents, or of X-Robots-Tag where a name may limit them to one agent."""
    found: set[str] = set()
    for value in values:
        if for_quote and len(value) >= MAX_VALUE_CHARS:
            found.add("nosnippet")     # the reader or fetcher may have dropped a restriction
        ours = True
        for part in value[:MAX_VALUE_CHARS].lower().split(","):
            name, colon, rest = part.strip().partition(":")
            name = name.strip()
            if colon and header and name not in _VALUED_DIRECTIVES:
                # "otherbot: noindex, nofollow" addresses the rest of the list to that agent.
                ours = name in {"robots", ROBOT_AGENT.lower()}
                name = rest.strip()
                colon = ""
                if for_quote:
                    name, colon, rest = name.partition(":")
                    name = name.strip()
            if colon and name in _VALUED_DIRECTIVES:
                if for_quote and ours and name == "max-snippet" and rest.strip() != "-1":
                    found.add("nosnippet")    # evidence must be an intact passage
                continue
            if for_quote and len(found) >= MAX_DIRECTIVES:
                found.add("nosnippet")
            if ours and _DIRECTIVE.fullmatch(name) and len(found) < MAX_DIRECTIVES:
                found.update({"noindex", "nofollow"} if name == "none" else {name})
    return found


def meta_entries(nodes, attributes: tuple[str, ...]):
    """(lowercase key, raw content) of meta elements; the first non-empty attribute names the key."""
    for node in nodes:
        key = next((value for name in attributes if (value := node.get(name))), "")
        yield key.lower(), node.get("content", "")


def collect_links(hrefs, resolve, *, limit: int, char_limit: int | None = None) -> tuple[list[str], bool]:
    """Distinct resolved targets in page order, and whether a bound left some out."""
    links: dict[str, None] = {}
    chars, cut = 0, False
    for href in hrefs:
        target = resolve(href)
        if not target or target in links:
            continue
        if len(links) >= limit or (char_limit is not None and chars + len(target) > char_limit):
            cut = True
            if char_limit is None:
                break       # the count is full: nothing later can fit
            continue        # a shorter link may still fit
        links[target] = None
        chars += len(target)
    return list(links), cut


def _meta_values(root, keys: set[str]) -> list[tuple[str, str]]:
    values = []
    for key, raw in meta_entries(root.xpath("//head/meta[@content]"), ("name", "property", "itemprop")):
        content = _SPACE.sub(" ", raw).strip()
        if key in keys and content:
            values.append((key, content[:2000]))
    return values


def _explicit_date(root) -> tuple[str | None, dict | None]:
    # Deliberately exclude page modification, copyright/footer years and dates
    # guessed from URL paths. Unknown publication time stays unknown.
    candidates = _meta_values(root, {"article:published_time"})
    for node in root.xpath('//script[@type="application/ld+json"]')[:20]:
        raw = node.text or ""
        if len(raw) > 256_000:
            continue
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        queue = [(value, 0)]
        checked = 0
        while queue and checked < 200:
            item, depth = queue.pop(0)
            checked += 1
            if depth > 6:
                continue
            if isinstance(item, list):
                queue.extend((child, depth + 1) for child in item[:100])
            elif isinstance(item, dict):
                types = item.get("@type", [])
                types = [types] if isinstance(types, str) else types
                if (not types or any(isinstance(t, str) and t in {"Article", "NewsArticle", "BlogPosting", "ScholarlyArticle",
                                          "TechArticle", "WebPage", "Course", "LearningResource"}
                                     for t in types)) and isinstance(item.get("datePublished"), str):
                    candidates.append(("json-ld:datePublished", item["datePublished"][:200]))
                # Inspect graph/main-page objects, not author biographies or arbitrary nested dates.
                for key in ("@graph", "mainEntity", "mainEntityOfPage"):
                    if key in item:
                        queue.append((item[key], depth + 1))
    candidates.extend(_meta_values(root, {"citation_publication_date", "citation_date", "dc.date", "dcterms.date"}))
    for source, raw in candidates:
        normalized = raw.strip().replace("/", "-")
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized):
                normalized = date.fromisoformat(normalized).isoformat()
            else:
                normalized = datetime.fromisoformat(normalized.replace("Z", "+00:00")).isoformat()
        except ValueError:
            continue
        return normalized, {"source": source if source.startswith("json-ld:") else f"meta:{source}",
                            "raw": raw}
    return None, None


def _publication_dates_compatible(first: str, second: str) -> bool:
    # A day-only value cannot contradict a time on that explicit source day.
    # Aware datetimes compare as instants, so +00:00 and -05:00 are not false
    # conflicts. Never invent a timezone for an unzoned source timestamp.
    if len(first) == 10 or len(second) == 10:
        return first[:10] == second[:10]
    try:
        return datetime.fromisoformat(first.replace("Z", "+00:00")) == datetime.fromisoformat(second.replace("Z", "+00:00"))
    except ValueError:
        return first == second


# Trafilatura's generic byline markers match class/id substrings, so markers
# such as Wikipedia's "authority-control" navbox become an author.
_AUTHOR_PREFIX_WORD = re.compile(r"author(?=i[stz])", re.I)


def _heuristic_author(root, author: str) -> str | None:
    """Recheck a byline guess without words like authority/authorize as markers."""
    def marked(node) -> bool:
        return isinstance(node.tag, str) and any(
            _AUTHOR_PREFIX_WORD.search(node.get(attribute, "")) for attribute in ("class", "id"))

    if not any(marked(node) for node in root.iter()):
        return author
    from trafilatura.metadata import extract_author

    if extract_author(root) != author:
        return author  # Metadata or JSON-LD supplied it, not the byline heuristic.
    clean = copy.deepcopy(root)
    for node in clean.iter():
        if marked(node):
            for attribute in ("class", "id"):
                if value := node.get(attribute):
                    node.set(attribute, _AUTHOR_PREFIX_WORD.sub("auth-", value))
    return extract_author(clean)


def _authors(root, meta) -> list[str]:
    explicit = _meta_values(root, {"citation_author"})
    if not explicit:
        explicit = _meta_values(root, {"author", "article:author", "dc.creator"})
    if explicit:
        return list(dict.fromkeys(value for _, value in explicit))[:50]
    author = _heuristic_author(root, meta.author) if meta and meta.author else None
    return [author] if author else []


def _breadcrumb_title(root):
    """Some sites publish Home as og:title and the page path as og:site_name."""
    titles = root.xpath("./head/title")
    trails = _meta_values(root, {"og:site_name"})
    if (len(titles) != 1 or len(trails) != 1
            or _meta_values(root, {"og:title"}) != [("og:title", "Home")]):
        return None
    title = _text(titles[0])
    trail = trails[0][1]
    if len(title) > 200 or title not in {trail, trail + ">상세"}:
        return None
    parts = [part.strip() for part in trail.split(">")]
    if not (2 <= len(parts) <= 8 and all(parts) and re.search("[가-힣]{2}", parts[-1])):
        return None
    headings = [h for h in root.xpath("./body//h1|./body//h2")
                if _SPACE.sub(" ", h.text or "").strip() == _text(h) == parts[-1] and _record_visible(h)
                and not any(n.tag in {"a", "aside", "form", "button", "details"}
                            for n in (h, *h.iterancestors()))]
    return title if len(headings) == 1 else None


def _document_doi_metadata(root) -> dict:
    """Document-level DOI claims only; body references are not work identity."""
    observations = []
    valid = {}
    truncated = invalid = False
    for element in root.xpath("./head//meta"):
        name = (element.get("name") or element.get("property") or "").lower()
        if name not in {"citation_doi", "dc.identifier", "dc.identifier.doi", "prism.doi"}:
            continue
        raw = element.get("content")
        if not raw:
            continue
        overlong = len(raw) > 4096
        try:
            normalized = canonical_doi(raw) if not overlong else None
        except ValueError:
            normalized = None
        if normalized is None and name == "dc.identifier":
            continue  # Generic DC identifiers may be ISBNs or ordinary URLs.
        invalid |= normalized is None
        truncated |= overlong or len(observations) >= 100
        if len(observations) < 100:
            observations.append({"raw": raw[:4096], "normalized": normalized,
                                 "source": f"html head meta {name}", "verified": False,
                                 **({"raw_truncated": True} if overlong else {})})
        if normalized and len(valid) < 2:
            valid.setdefault(normalized, raw)
    if not observations:
        return {}
    metadata = {"doi_observations": observations,
                "doi_observations_truncated": truncated,
                "doi_ambiguous": len(valid) > 1 or truncated or invalid}
    if len(valid) == 1 and not metadata["doi_ambiguous"]:
        metadata["identifiers"] = {"doi": next(iter(valid.values()))}
        metadata["identity_provenance"] = {"source": "html head DOI metadata", "verified": False}
    return metadata
