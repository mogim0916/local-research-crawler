"""Select a standalone Research Square version export and retain its bibliography."""

from __future__ import annotations

import copy
import re

from lxml import html

from local_crawler.source_research_square import (
    _clean_body,
    _CORE_SECTION,
    _LEGACY_DOI,
    _NON_BODY_SECTIONS,
    _publisher_path,
    _text,
    _VERSION_PATH,
)


_DOI_URL = "https://doi.org/"


def _export_version(url: str) -> re.Match | None:
    path = _publisher_path(url) or ""
    return _VERSION_PATH.fullmatch(path.removesuffix(".html")) if path.endswith(".html") else None


def is_research_square_export(url: str) -> bool:
    """Recognize only the publisher's direct standalone version-export route."""
    return _export_version(url) is not None


def _legacy_identity(proof: dict | None, article_id: str, version: str, title: str, doi: str) -> bool:
    if proof is None:
        return False
    canonical = proof.get("source_canonical_href") or ""
    if canonical.startswith("'https://"):
        canonical = canonical[1:]
    return (
        _publisher_path(canonical) == f"/article/{article_id}/{version}"
        and (proof.get("article_id"), proof.get("version"), proof.get("observed_title"), proof.get("observed_doi"))
        == (article_id, version, title, doi)
    )


def select_research_square_export(root, url: str, *, verified_interactive: dict | None = None):
    """Read the saved export's own content, including ordered bibliography items.

    A modern DOI binds work and version to the request path. Legacy DOI
    numbering needs independent identity evidence from the matching official
    interactive version. Supply its verified selector metadata if available.
    The export provides no separate byline, publication day or PDF href.
    """
    match = _export_version(url)
    if match is None:
        return None
    article_id, version = match.groups()
    children = root.xpath("//body/*[not(self::script)]")
    if len(children) < 3 or [child.tag for child in children[:2]] != ["h1", "p"]:
        return None
    head_titles = root.xpath("//head/title")
    title = _text(children[0])
    if len(head_titles) != 1 or not title or title != _text(head_titles[0]):
        return None
    if len(root.xpath("//body//h1")) != 1:
        return None
    if root.xpath('//head/link[contains(concat(" ", normalize-space(@rel), " "), " canonical ")]'):
        return None  # The observed export has no canonical link.

    doi_links = children[1].xpath("./a[@href]")
    if len(doi_links) != 1:
        return None
    doi_href = doi_links[0].get("href")
    if (not doi_href.startswith(_DOI_URL) or _text(doi_links[0]) != doi_href
            or _text(children[1]) != "DOI: " + doi_href):
        return None
    doi = doi_href.removeprefix(_DOI_URL)
    legacy_match = _LEGACY_DOI.fullmatch(doi)
    legacy = legacy_match is not None and legacy_match[1] == version
    if doi != f"10.21203/rs.3.{article_id}/{version}" and not (
            legacy and _legacy_identity(verified_interactive, article_id, version, title, doi)):
        return None

    content = html.Element("div")
    observed_sections = []
    inline_assets = []
    abstract_count = 0
    prose_sections = 0
    has_core = False
    ordered_references = 0
    for section in children[2:]:
        parts = section.xpath("./*")
        if section.tag != "div" or len(parts) != 2 or any(part.tag != "div" for part in parts):
            return None
        headings = parts[0].xpath("./*")
        if len(headings) != 1 or headings[0].tag != "h2" or not (label := _text(headings[0])):
            return None
        name = re.sub(r"^\d+[.)]\s*", "", label.casefold())
        saved = copy.deepcopy(section)
        inner = saved[1]
        _clean_body(inner, inline_assets)
        chars = len(_text(inner))
        observed_sections.append({"heading": label, "rendered_text_chars": chars})
        if name == "abstract" and chars:
            abstract_count += 1
        if name in {"references", "resources"}:
            ordered_references += len(inner.xpath(".//ol/li"))
        if name not in _NON_BODY_SECTIONS and chars >= 120 and inner.xpath(".//p|.//blockquote|.//li"):
            prose_sections += 1
            has_core |= bool(_CORE_SECTION.search(name))
        content.append(saved)

    full = abstract_count == 1 and prose_sections >= 2 and has_core
    metadata = {
        "observed_title": title,
        "title_provenance": "standalone export h1 and head title",
        "visible_authors": [],
        "author_provenance": None,
        "observed_publication_date": None,
        "publication_date_provenance": None,
        "observed_doi": doi,
        "doi_provenance": "standalone export visible DOI and href",
        "identity_provenance": ("DOI/title cross-checked against verified interactive version" if legacy
                                else "standalone DOI matches requested work and version"),
        "article_id": article_id,
        "version": version,
        "publication_type": "preprint",
        "peer_reviewed": None,
        "same_version_pdf_candidates": [],
        "observed_sections": observed_sections,
        "ordered_reference_count": ordered_references,
        "inline_image_sources": inline_assets,
        "body_status": "rendered_article_sections" if full else "metadata_only",
    }
    return (content if full else None), metadata
