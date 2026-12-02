"""Select the server-rendered accordion of a versioned Research Square preprint."""

from __future__ import annotations

import copy
from datetime import date
import hashlib
import re
from urllib.parse import urljoin, urlsplit

from lxml import html


_HOSTS = {"researchsquare.com", "www.researchsquare.com"}
_VERSION_PATH = re.compile(r"/article/(rs-[1-9][0-9]*)/(v[1-9][0-9]*)")
_LEGACY_DOI = re.compile(r"10\.21203/rs\.2\.[0-9]+/(v[1-9][0-9]*)")
_CORE_SECTION = re.compile(r"\b(?:methods?|methodology|materials|results?|findings|discussion)\b")
_NON_BODY_SECTIONS = {
    "abstract", "abbreviations", "additional declarations", "acknowledgments",
    "acknowledgements", "declarations", "figures", "keywords", "references",
    "resources", "supplementary figures", "supplementary information",
}
_CONTROLS = ".//script|.//style|.//template|.//form|.//nav|.//iframe|.//object|.//embed|.//input"


def _class(name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _text(node) -> str:
    return " ".join(node.text_content().split())


def _publisher_path(url: str, *, allow_query: bool = False) -> str | None:
    try:
        target = urlsplit(url)
        if (target.scheme == "https" and target.hostname in _HOSTS
                and target.username is None and target.password is None
                and target.port in {None, 443} and not target.fragment
                and (allow_query or not target.query)):
            return target.path
    except ValueError:
        pass
    return None


def is_research_square_version(url: str) -> bool:
    """Identify this adapter's exact direct HTML route, even if content fails validation."""
    return _VERSION_PATH.fullmatch(_publisher_path(url) or "") is not None


def _metadata(root, column, article_id: str, version: str, url: str, canonical: str) -> dict | None:
    def citation(name: str) -> str:
        values = root.xpath('//head/meta[@name=$name]/@content', name="citation_" + name)
        return " ".join(values[0].split()) if len(values) == 1 else ""

    headings = column.xpath(".//h1")
    if len(headings) != 1:
        return None
    title = _text(headings[0])
    # lxml repairs the publisher's h1 with a nested p into adjacent elements.
    adjacent_title = headings[0].xpath("following-sibling::*[1][self::p]")
    if not title and adjacent_title:
        title = _text(adjacent_title[0])
    if not title or title != citation("title"):
        return None

    doi = citation("doi")
    legacy_doi = _LEGACY_DOI.fullmatch(doi)
    if doi != f"10.21203/rs.3.{article_id}/{version}" and (
            legacy_doi is None or legacy_doi[1] != version):
        return None
    status_regions = column.xpath("./div[" + _class("tw-bg-gray-50") + " and "
                                  + _class("tw-py-3") + "]")
    status_text = list(dict.fromkeys(filter(None, (
        _text(p) for region in status_regions for p in region.xpath(".//p")
    ))))
    if [line for line in status_text if line.startswith("https://doi.org/")] != ["https://doi.org/" + doi]:
        return None
    if not any(line.startswith("This is a preprint;") for line in status_text):
        return None

    byline_nodes = column.xpath("./div[" + _class("tw-px-4") + "]/div/button/div/div/p")
    byline = _text(byline_nodes[0]) if len(byline_nodes) == 1 else ""
    posted = citation("publication_date")
    try:
        if date.fromisoformat(posted).isoformat() != posted:
            return None
    except ValueError:
        return None
    if not byline:
        return None

    pdf = {}
    path = f"/article/{article_id}/{version}.pdf"
    for href in column.xpath('./div//a[@data-track-context="article pdf" and @data-track-label=$id]/@href',
                             id=article_id):
        try:
            absolute = urljoin(url, href)
        except ValueError:
            continue
        if _publisher_path(absolute, allow_query=True) == path:
            pdf[absolute] = {"url": absolute, "raw_href": href, "version": version}
    return {
        "observed_title": title,
        "title_provenance": "article h1 and citation_title",
        "visible_authors": [name.strip() for name in byline.split(", ") if name.strip()],
        "author_provenance": {"source": "article author byline", "raw": byline},
        "observed_publication_date": posted,
        "publication_date_provenance": "citation_publication_date",
        "observed_doi": doi,
        "doi_provenance": "citation_doi and version DOI in visible preprint status",
        "article_id": article_id,
        "version": version,
        "source_canonical_href": canonical,
        "publication_type": "preprint",
        "peer_reviewed": False,
        "visible_publication_status": status_text,
        "same_version_pdf_candidates": list(pdf.values()),
    }


def _clean_body(body, inline_assets: list[dict]) -> None:
    for node in body.xpath(_CONTROLS):
        # The common converter preserves explicit mathematical literals.
        if node.tag != "script" or not node.get("type", "").lower().startswith("math/tex"):
            node.drop_tree()
    for button in body.xpath(".//button"):
        if button.xpath(".//img[@src or @srcset]"):
            button.drop_tag()
        else:
            button.drop_tree()
    for image in body.xpath('.//img[starts-with(@src,"data:")]'):
        source = image.attrib.pop("src")
        inline_assets.append({
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "media_type": source.split(";", 1)[0].split(",", 1)[0].removeprefix("data:"),
            "alt": image.get("alt", ""),
        })


def select_research_square(root, url: str):
    """Return a verified body copy and metadata, or metadata only for an exact preprint.

    An unrecognized route, article identity or publisher template returns None.
    A recognized version without a sufficient rendered body returns (None, metadata)
    with the exact-version PDF candidates observed in its own navigation.
    """
    path = _publisher_path(url)
    version_match = _VERSION_PATH.fullmatch(path or "")
    if version_match is None:
        return None
    canonicals = root.xpath('//head/link[contains(concat(" ", normalize-space(@rel), " "),'
                            ' " canonical ")]/@href')
    if len(canonicals) != 1:
        return None
    canonical = canonicals[0]
    # Saved versions carry a literal leading publisher apostrophe in this attribute.
    scoped_canonical = canonical.removeprefix("'") if canonical.startswith("'https://") else canonical
    if _publisher_path(scoped_canonical) != path:
        return None
    columns = root.xpath("//body//div[" + _class("tw-max-w-reading") + " and .//h1]")
    if len(columns) != 1:
        return None
    column = columns[0]
    article_id, version = version_match.groups()
    metadata = _metadata(root, column, article_id, version, url, canonical)
    if metadata is None:
        return None

    content = html.Element("div")
    observed_sections = []
    inline_assets = []
    abstract_count = 0
    core_body_count = 0
    prose_sections = 0
    missing_sections = []
    for panel in column.xpath("./div[./div[1]//button//h2]"):
        headings = panel.xpath("./div[1]//button//h2")
        if len(headings) != 1 or not (label := _text(headings[0])):
            return None
        name = re.sub(r"^\d+[.)]\s*", "", label.casefold())
        children = panel.xpath("./*")
        if len(children) != 2 or children[1].tag != "div" or "tw-pb-1" not in children[1].classes:
            missing_sections.append(label)
            observed_sections.append({"heading": label, "rendered_text_chars": 0})
            continue
        body = copy.deepcopy(children[1])
        _clean_body(body, inline_assets)
        rendered_chars = len(_text(body))
        observed_sections.append({"heading": label, "rendered_text_chars": rendered_chars})
        if name == "abstract" and rendered_chars:
            abstract_count += 1
        if name not in _NON_BODY_SECTIONS and rendered_chars >= 120 and any(
                _text(p) for p in body.xpath(".//p|.//blockquote|.//li")):
            prose_sections += 1
            core_body_count += bool(_CORE_SECTION.search(name))
        section = html.Element("section")
        heading = html.Element("h2")
        heading.text = label
        section.append(heading)
        section.append(body)
        content.append(section)

    metadata["observed_sections"] = observed_sections
    metadata["inline_image_sources"] = inline_assets
    if missing_sections or abstract_count != 1 or prose_sections < 2 or not core_body_count:
        metadata["body_status"] = "metadata_only"
        metadata["missing_rendered_sections"] = missing_sections
        return None, metadata
    metadata["body_status"] = "rendered_article_sections"
    return content, metadata
