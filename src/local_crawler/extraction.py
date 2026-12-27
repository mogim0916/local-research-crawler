"""Article extraction with explicit adapters for educational course materials.

Metadata and quality flags describe observable source markup. They do not claim
that a model has checked the meaning, equations, or pedagogical correctness.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import trafilatura
from lxml import html as lxml_html

from ._navigation_evidence import html_navigation_only
from .html_body import _authored_body_copy, _prune_generic_body, _prune_recovered_structure
from .html_dom import (
    ExtractionError, MAX_IMAGES, MAX_LINKS, MAX_RESOURCES, _BODY_HEADING, _HEADING_INLINE,
    _REGION_PROSE, _SPACE, SPEAKS, _absolute_url, _classes, _drop, _first,
    _form_visible_text, _login_form, _plain_size, _text,
)
from .html_encoding import invalid_reference_probe, mark_encoding_limits
from .html_facts import (
    _authors, _breadcrumb_title, _document_doi_metadata, _explicit_date, _meta_values,
    _publication_dates_compatible,
)
from .html_images import _embedded_image_inventory, _images, _preserve_inline_symbols
from .html_links import (
    _links_and_resources, _resource_type, _restrict_metadata_downloads, _script_resource_diagnostics,
)
from .html_regions import (
    _authored_form, _generic_body_scope, _public_main_blocks, _select_content, _source_structure_scope,
)
from .html_render import (
    RenderOptions, _preserve_block_heading_links, _separate_adjacent_links, _unwrap_layout_tables, mark_source_tables,
    render_markdown,
)
from .html_select import FRONT_PAGE, select_text
from .html_sites import (
    _GITHUB_BLOB_CONTRACT, _SCRIBD_DOCUMENT_CONTRACT, _clean_excelsior_grammar, _excelsior_h5p_ids,
    _excelsior_h5p_sources, _excelsior_lesson_entry, _file_wrapper_page, _nikl_header,
    _prepare_excelsior_lesson_paragraphs, _prepare_sep_prose, _research_square_metadata_content,
    _select_generated_description, _select_github_blob, _sep_article_regions, _source_answer_markers,
    _uvu_handout_figures, html_source_contract,
)
from .html_state import parse_page
from .html_visibility import (
    HTML_VISIBILITY_REVISION, _body_access_limited, _body_restricted, _body_visible,
    _check_interstitial, _disclosure_access_limited, _prune_static_html, _public_disclosures, _recovery_restricted, _visible_body_nodes,
)
from .network import normalize_url
from .page_source import ParsedPage
from .scholarly_landing import classify_scholarly_landing
from .site_navigation import NavigationScope, embedded_from_tree
from .source_dates import extract_source_dates
from .source_federal_register import select_federal_register
from .source_kff_news import select_kff_news
from .source_learning_html import clld_table_marker, learning_template, select_learning_html
from .source_public_web_html import select_public_web_html
from .source_research_square import is_research_square_version, select_research_square
from .source_research_square_export import is_research_square_export, select_research_square_export
from .source_sapiens import select_sapiens
from .structured_meta import extract_structured_metadata
from .wiki_extract import select_wiki_content


def extract_html_page(raw: bytes, url: str, *, content_type: str = "", page: ParsedPage | None = None) -> dict:
    """Extract readable content while preserving educational links, math and provenance."""
    page = page or ParsedPage(raw, url, content_type)
    decoded = page.text
    uncertain = page.encoding["uncertain"]

    def read(tree, *, whole_page=False, warnings=page.warnings):
        # Each reading owns its tree and its notes: it prunes the one and adds to the other.
        if tree is None:
            raise ExtractionError("HTML could not be parsed.", code="empty")
        return _extract_tree(raw, url, tree, copy.deepcopy(page.encoding), list(warnings), whole_page=whole_page)

    result = read(page.copy())
    whole_page = _nearly_empty(result) and FRONT_PAGE.fullmatch(urlsplit(url).path) is not None
    if whole_page:
        try:
            wider = read(page.copy(), whole_page=True)
        except ExtractionError:
            wider = result
        whole_page = (wider.get("full_text") is not False
                      and _plain_size(wider["markdown"]) >= max(300, 3 * _plain_size(result["markdown"])))
        if whole_page:
            result = wider
    lost_reference = False
    if not uncertain and (probe := invalid_reference_probe(decoded)):
        # Apply exactly the same public-text selection to the diagnostic copy.
        # Never return the copy or substitute its text in the original page.
        try:
            checked = read(parse_page(probe), whole_page=whole_page, warnings=[])
            lost_reference = "\ufffd" in checked["markdown"] or "\ufffd" in (checked.get("title") or "")
        except ExtractionError:
            lost_reference = True
    return mark_encoding_limits(result, raw=raw, lost_reference=lost_reference)


def _nearly_empty(page: dict) -> bool:
    """An ordinary page whose chosen region said almost nothing, for no reason we already reported."""
    return (page["quality"].get("adapter") == "generic" and page.get("full_text") is not False
            and _plain_size(page["markdown"]) < _REGION_PROSE)


@dataclass
class _Reading:
    """One pass over one tree: what the steps below learn and hand on."""

    raw: bytes
    url: str
    root: lxml_html.HtmlElement
    encoding: dict
    decoding_warnings: list
    whole_page: bool
    # Interstitial and visibility.
    pruned: object = None
    image_ordinals: list | None = None
    script_indices: dict | None = None
    # Metadata.
    doi_metadata: dict = field(default_factory=dict)
    structured_metadata: dict | None = None
    scholarly_landing: dict | None = None
    navigation: NavigationScope = field(default_factory=NavigationScope)
    meta: object = None
    citation_titles: list = field(default_factory=list)
    title: str = ""
    authors: list = field(default_factory=list)
    source_contract: str | None = None
    published_at: str | None = None
    date_provenance: dict | None = None
    source_dates: dict = field(default_factory=dict)
    date_warnings: list = field(default_factory=list)
    # Adapter choice.
    adapter: str = "generic"
    content: object = None
    resource_root: object = None
    learning_adapter: str | None = None
    learning: object = None
    wiki: dict | None = None
    public_web: object = None
    kff: dict | None = None
    research_square_adapter: str | None = None
    research_square: dict | None = None
    # Body choice.
    scope: object = None
    authored_body: bool = False
    access_limited: bool = False
    disclosures: object = None
    recovery_mode: str | None = None
    retained_image_source: dict | None = None
    record_title: str | None = None
    omissions: set = field(default_factory=set)
    excelsior_h5p_ids: list = field(default_factory=list)
    excelsior_h5p_sources: list = field(default_factory=list)
    # What the chosen adapter's own markup states.
    federal_register: dict | None = None
    sapiens: dict | None = None
    nikl: dict | None = None
    # The body as it is cleaned and written.
    content_forms_unwrapped: int = 0
    noncontent_forms_removed: int = 0
    embedded_images: dict = field(default_factory=dict)
    inline_symbols: list = field(default_factory=list)
    images: list = field(default_factory=list)
    image_count: int = 0
    navigation_only: bool = False
    engine: str = ""
    selection_warnings: list = field(default_factory=list)
    rendered: object = None


def _extract_tree(raw, url, root, encoding, decoding_warnings, *, whole_page=False) -> dict:
    reading = _Reading(raw, url, root, encoding, decoding_warnings, whole_page)
    _screen(reading)
    _read_metadata(reading)
    if (wrapper := _FILE_WRAPPERS.get(reading.source_contract)) and (result := wrapper(reading)) is not None:
        return result
    _read_dates(reading)
    _choose_adapter(reading)
    if reading.adapter == "generic":
        _choose_body(reading)
        _apply_restrictions(reading)
        _read_excelsior(reading)
    _read_source_claims(reading)
    answer_markers = _source_answer_markers(reading.content)
    script_diagnostics = _script_resource_diagnostics(reading.root, reading.navigation)
    _drop_controls(reading)
    uvu_figures, sep_prose_marks, sep_figures = _read_pictures(reading)
    links, resources, resource_count = _read_links(reading)
    _resolve_addresses(reading)
    _write_markdown(reading, uvu_figures, sep_prose_marks, sep_figures)
    return _page_dict(reading, answer_markers, script_diagnostics, links, resources, resource_count)


# ---- Interstitial and visibility ----

def _screen(reading: _Reading) -> None:
    """Refuse interstitials, then remove what a reader of the page would not see."""
    _check_interstitial(reading.root, reading.url)
    mark_source_tables(reading.root)    # judged before anything is cut away
    reading.pruned = _prune_static_html(reading.root, preserve_gaps=True)
    if reading.pruned is not None:
        reading.image_ordinals, reading.script_indices = reading.pruned


# ---- Metadata ----

def _drop_figure_carousel_heading(root) -> None:
    # The thumbnail carousel renders as an empty "Figures" heading; drop only that heading and
    # keep the carousel images so the image inventory (and its "Figure N" alt text) is unchanged.
    for heading in root.xpath('//*[@id="figure-carousel-section"]/h2'):
        heading.drop_tree()


_HOST_PREPARATIONS = {"journals.plos.org": _drop_figure_carousel_heading}
# Hosts whose head title is generic: the page's own heading names the item.
_HOST_TITLES = {
    "oyc.yale.edu": '//*[' + _classes("session-full__title") + ']',
    "see.stanford.edu": '//*[' + _classes("video-player") + ']//h2',
}


def _read_metadata(reading: _Reading) -> None:
    root, url = reading.root, reading.url
    host = (urlsplit(url).hostname or "").lower()
    reading.doi_metadata = _document_doi_metadata(root)
    reading.structured_metadata = extract_structured_metadata(root, script_indices=reading.script_indices)
    if prepare := _HOST_PREPARATIONS.get(host):
        prepare(root)
    reading.scholarly_landing = classify_scholarly_landing(root, url)
    if reading.scholarly_landing:
        _restrict_metadata_downloads(root, url, reading.scholarly_landing, reading.navigation)
    # Trafilatura supplies fallback titles and authors. Publication dates use
    # the source observations below, so the extensive date search is redundant.
    try:
        reading.meta = trafilatura.extract_metadata(copy.deepcopy(root), default_url=url, extensive=False)
    except (ValueError, OverflowError):   # e.g. an impossible time zone in a date the page invented
        reading.meta = None
    reading.citation_titles = _meta_values(root, {"citation_title"})
    reading.title = (reading.citation_titles[0][1] if reading.citation_titles
                     else reading.meta.title if reading.meta and reading.meta.title else url)
    reading.source_contract = html_source_contract(url)
    if host in _HOST_TITLES and (heading := _first(root.xpath(_HOST_TITLES[host]))) is not None:
        reading.title = _text(heading)


def _github_file_page(reading: _Reading) -> dict:
    markdown, quality = _select_github_blob(reading.root, reading.url)
    return _file_wrapper_page(
        reading.title, quality["adapter"], reading.encoding,
        reading.decoding_warnings + ([] if markdown else [
            "저장된 GitHub 파일 화면에서 완전한 공개 원문을 확인하지 못했습니다."
        ]),
        scope=quality["source_scope"], markdown=markdown,
        quality={**quality, "html_source_contract": reading.source_contract,
                 "html_visibility_revision": HTML_VISIBILITY_REVISION},
    )


def _scribd_description_page(reading: _Reading) -> dict | None:
    generated = _select_generated_description(reading.root)
    if generated is None:
        return None
    observed_title, metadata = generated
    warning = ("발행 화면의 AI 설명은 문서 원문이 아니며 메타데이터로 표시됩니다." if metadata else
               "발행 화면에 AI 설명 표시가 있으나 공개 설명과 문서의 대응을 확인하지 못했습니다.")
    head_title = _SPACE.sub(" ", "".join(reading.root.xpath("/html/head/title/text()"))).strip()
    return _file_wrapper_page(
        observed_title or head_title or reading.url,
        "document-wrapper-metadata", reading.encoding,
        [*reading.decoding_warnings, warning],
        scope="generated_description_metadata_only",
        metadata=metadata, quality={"html_source_contract": reading.source_contract,
                                    "html_visibility_revision": HTML_VISIBILITY_REVISION},
    )


# Pages that only wrap a file: they are answered from the wrapper alone, without an article body.
_FILE_WRAPPERS = {_GITHUB_BLOB_CONTRACT: _github_file_page, _SCRIBD_DOCUMENT_CONTRACT: _scribd_description_page}


def _read_dates(reading: _Reading) -> None:
    published_at, date_provenance = _explicit_date(reading.root)
    source_dates = extract_source_dates(reading.root, reading.url)
    date_warnings = list(source_dates.pop("warnings"))
    primary_publication = source_dates.pop("microdata_published_at")
    primary_provenance = source_dates.pop("microdata_date_provenance")
    observed_publications = source_dates["publication_date_observations"]
    if published_at is not None:
        explicit = {"value": published_at, "valid": True,
                    "raw": date_provenance.get("raw", published_at) if date_provenance else published_at,
                    "source": date_provenance.get("source", "explicit publication metadata") if date_provenance else "explicit publication metadata",
                    "scope": "document publication metadata"}
        conflict = source_dates["publication_date_ambiguous"] or any(
            item["valid"] and not _publication_dates_compatible(published_at, item["value"])
            for item in observed_publications)
        observed_publications.insert(0, explicit)
        if conflict:
            source_dates["publication_date_ambiguous"] = True
            published_at, date_provenance = None, None
            date_warnings.append("명시 발행 메타데이터와 본문 발행 시각이 일치하지 않습니다. 관찰값을 보존하고 발행 시각을 미확정으로 남겼습니다.")
    elif primary_publication is not None:
        published_at, date_provenance = primary_publication, primary_provenance
    if len(observed_publications) > 100:
        source_dates["publication_date_observations_truncated"] = True
        source_dates["publication_date_observations"] = observed_publications[:100]
    reading.published_at, reading.date_provenance = published_at, date_provenance
    reading.source_dates, reading.date_warnings = source_dates, date_warnings


# ---- Adapter choice ----
# Each adapter returns True once it has set the content, the resource root and the adapter name.

def _research_square_adapter(reading: _Reading) -> bool:
    root, url = reading.root, reading.url
    if is_research_square_version(url):
        adapter, select = "research-square-versioned-article", select_research_square
    elif is_research_square_export(url):
        adapter, select = "research-square-standalone-export", select_research_square_export
    else:
        return False
    reading.research_square_adapter = adapter     # kept even when unresolved: the page is then only suspect
    selection = select(root, url)
    if selection is None:
        return False
    content, metadata = selection
    reading.research_square = metadata
    _restrict_metadata_downloads(root, url, metadata, reading.navigation, preprint=True)
    if content is None:
        content = _research_square_metadata_content(metadata)
        reading.scholarly_landing = {
            "template": adapter,
            "source_region": "verified version identity",
            "abstracts": [],
            "full_text_links": [item["url"] for item in metadata["same_version_pdf_candidates"]],
        }
    reading.adapter, reading.content, reading.resource_root = adapter, content, content
    return True


def _learning_adapter(reading: _Reading) -> bool:
    reading.learning_adapter = learning_template(reading.url)
    if reading.learning_adapter:
        reading.learning = select_learning_html(reading.root, reading.url, reading.learning_adapter)
    if reading.learning is None:
        return False
    reading.content = reading.resource_root = reading.learning.content
    reading.adapter = reading.learning.adapter
    return True


def _kff_adapter(reading: _Reading) -> bool:
    selection = select_kff_news(reading.root, reading.url)
    if selection is None:
        return False
    reading.content, reading.kff = selection
    reading.adapter, reading.resource_root = "kff-health-news-article", reading.content
    return True


def _mediawiki_adapter(reading: _Reading) -> bool:
    reading.wiki = select_wiki_content(reading.root, reading.url)
    if reading.wiki is None:
        return False
    content = reading.resource_root = reading.wiki["content"]
    reading.adapter = "html-mediawiki"
    headings = _visible_body_nodes(reading.root, "//main//h1[@id='firstHeading']")
    if (len(headings) == 1 and not content.xpath(".//h1")
            and all(_body_visible(node) and node.tag in _HEADING_INLINE
                    for node in headings[0].iterdescendants() if isinstance(node.tag, str))):
        wrapper = lxml_html.Element("div")
        heading = copy.deepcopy(headings[0])
        heading.tail = None
        wrapper.extend((heading, content))
        content = wrapper
    reading.content = content
    return True


def _public_web_adapter(reading: _Reading) -> bool:
    reading.public_web = select_public_web_html(reading.root, reading.url)
    if reading.public_web is None:
        return False
    reading.content = reading.resource_root = reading.public_web.content
    reading.adapter = reading.public_web.adapter
    if reading.public_web.title is not None:
        reading.title = reading.public_web.title
    return True


def _region_adapter(reading: _Reading) -> bool:
    reading.content, reading.adapter, reading.resource_root = _select_content(reading.root, reading.url)
    if reading.whole_page and reading.adapter == "generic" and (body := _first(reading.root.xpath("//body"))) is not None:
        reading.content, reading.resource_root = copy.deepcopy(body), body
    return True


# First match wins; the last one always matches.
_ADAPTERS = (_research_square_adapter, _learning_adapter, _kff_adapter, _mediawiki_adapter, _public_web_adapter,
             _region_adapter)


def _choose_adapter(reading: _Reading) -> None:
    any(adapter(reading) for adapter in _ADAPTERS)


# ---- Body choice (generic pages only) ----

def _choose_body(reading: _Reading) -> None:
    """Narrow an ordinary page to the body its markup declares, if it declares one."""
    if reading.scholarly_landing or reading.research_square_adapter:
        return
    for choose in (_public_blocks_body, _authored_body, _recovered_body):
        if choose(reading):
            break
    # Correct the displayed label only after body selection. A breadcrumb
    # does not independently establish that a text should be extracted.
    if not reading.citation_titles and reading.title == "Home":
        reading.title = _breadcrumb_title(reading.root) or reading.title


def _public_blocks_body(reading: _Reading) -> bool:
    root, resource_root = reading.root, reading.resource_root
    blocks = (_public_main_blocks(root, resource_root)
              if reading.pruned is None and not reading.whole_page else None)
    if blocks is None:
        return False
    reading.scope, parts = blocks
    # A page-wide guessed byline can belong to the excluded panel.
    # Keep explicit head metadata and the original restriction signal.
    reading.meta = None
    reading.access_limited = any(_body_access_limited(part) for part in (
        resource_root, *resource_root.iterancestors(), *reading.scope,
    ) if isinstance(part.tag, str))
    content = reading.content = reading.resource_root = lxml_html.Element("div")
    reading.retained_image_source = {}
    for part in parts:
        copied = copy.deepcopy(part)
        copied.tail = None
        content.append(copied)
        if part.find(".//img") is not None:
            reading.retained_image_source.update(zip(copied.iter(), part.iter(), strict=True))
    if reading.scope.tag == "article":  # Separate heading actions checked by _article_after_tools.
        for link in content.xpath(".//a"):
            link.drop_tree()
    if not reading.citation_titles and not _meta_values(root, {"og:title", "twitter:title"}):
        labels = root.xpath("./head/title[normalize-space()]") or content.xpath("./h1[normalize-space()]")
        reading.title = _text(labels[0]) if len(labels) == 1 else reading.url
    reading.authored_body = True
    return True


def _authored_body(reading: _Reading) -> bool:
    scope = reading.scope = _generic_body_scope(reading.root, reading.resource_root, reading.title)
    if scope is None:
        return False
    reading.content, copied_scope = _authored_body_copy(reading.resource_root, scope, reading.title)
    if scope.find(".//details") is not None and scope.find(".//img") is not None:
        reading.retained_image_source = dict(zip(copied_scope.iter(), scope.iter(), strict=True))
    reading.authored_body = True
    return True


def _recovered_body(reading: _Reading) -> bool:
    scope, recovery_mode, intro_heading, reading.record_title = _source_structure_scope(
        reading.root, reading.resource_root, reading.title, intact_dom=reading.pruned is None,
    )
    reading.scope = scope
    if scope is None:
        return False
    reading.recovery_mode = recovery_mode
    heading_path = []
    while intro_heading is not None and intro_heading is not scope:
        parent = intro_heading.getparent()
        heading_path.insert(0, parent.index(intro_heading))
        intro_heading = parent
    content = copy.deepcopy(scope)
    if scope.xpath(".//img"):
        reading.retained_image_source = dict(zip(content.iter(), scope.iter(), strict=True))
    _prune_recovered_structure(content, heading_path, reading.omissions)
    if recovery_mode == "tables":
        for heading in content.xpath(f".//*[{_BODY_HEADING}][hr]"):
            if not _text(heading):
                heading.drop_tag()  # A divider is not a section title.
    reading.content = reading.resource_root = content
    reading.authored_body = True
    return True


def _apply_restrictions(reading: _Reading) -> None:
    """Withhold a restricted body entirely; otherwise prune the restricted parts of it."""
    content, authored = reading.content, reading.authored_body
    source_scope = reading.scope if reading.scope is not None else reading.resource_root
    body_ancestry = (content, *source_scope.iterancestors())
    disclosures = reading.disclosures = _public_disclosures(content, source_scope, authored=authored)
    if disclosures is not None and content is not source_scope:
        body_ancestry += (source_scope,)
    if any(_body_restricted(node, authored=authored or source_scope.tag == "article")
           or (source_scope.tag == "article" and _recovery_restricted(node))
           or (node.tag == "form" and (_login_form(node) or node.get("role", "").strip().lower() == "search"))
           or (disclosures is not None and _disclosure_access_limited(node)) for node in body_ancestry):
        reading.access_limited = any(_body_access_limited(node)
                                     or (disclosures is not None and _disclosure_access_limited(node))
                                     for node in body_ancestry)
        reading.content = lxml_html.Element("div")
        reading.scope = None
    else:
        reading.access_limited |= _prune_generic_body(
            content, authored=authored, disclosures=disclosures, omissions=reading.omissions,
        )


def _read_excelsior(reading: _Reading) -> None:
    entry = _excelsior_lesson_entry(reading.root, reading.content, reading.resource_root, reading.url)
    if entry is None:
        return
    _prepare_excelsior_lesson_paragraphs(entry)
    reading.excelsior_h5p_ids = _excelsior_h5p_ids(entry)
    if _clean_excelsior_grammar(entry, reading.url):
        # Density filtering drops the transcript's final headings when
        # the print panel no longer follows them. Keep source structure.
        reading.adapter, reading.resource_root = "excelsior-grammar-lesson", reading.content
    if reading.excelsior_h5p_ids:
        reading.excelsior_h5p_sources = _excelsior_h5p_sources(reading.root, reading.excelsior_h5p_ids)


# ---- What the chosen source states about itself ----

def _federal_register_claims(reading: _Reading) -> None:
    claims = reading.federal_register = select_federal_register(reading.root, reading.url)[1]
    if not claims:
        return
    reading.title = claims["observed_title"] or claims["fallback_title"]
    # Agency and signatory are distinct roles, preserved in source metadata.
    reading.authors = []
    reading.published_at = claims["published_at"]
    reading.date_provenance = claims["date_provenance"]
    reading.source_dates["publication_date_observations"] = claims["publication_date_observations"]
    reading.source_dates["publication_date_ambiguous"] = claims["publication_date_ambiguous"]


def _sapiens_claims(reading: _Reading) -> None:
    claims = reading.sapiens = select_sapiens(reading.root, reading.url)[1]
    if claims:
        reading.title = claims["observed_title"] or reading.title
        reading.authors = claims["visible_authors"]


def _nikl_claims(reading: _Reading) -> None:
    claims = reading.nikl = _nikl_header(reading.root, reading.url)
    if claims:
        reading.title = claims["title"]
        if claims["author"]:
            reading.authors = [claims["author"]]


def _purdue_claims(reading: _Reading) -> None:
    reading.title = _text(reading.content.xpath('./h1[@id="main-heading"]')[0])


_SOURCE_CLAIMS = {
    "federal-register-document": _federal_register_claims,
    "sapiens-article": _sapiens_claims,
    "nikl-legacy-article": _nikl_claims,
    "purdue-owl-lesson": _purdue_claims,
}


def _read_source_claims(reading: _Reading) -> None:
    reading.authors = _authors(reading.root, reading.meta)
    # These two were verified by the adapter that chose the content.
    if reading.kff is not None:
        reading.title = reading.kff["observed_title"]
        reading.authors = reading.kff["visible_authors"]
    if reading.research_square is not None:
        reading.title = reading.research_square["observed_title"]
        reading.authors = reading.research_square["visible_authors"]
        if reading.research_square_adapter == "research-square-standalone-export":
            reading.published_at = reading.date_provenance = None
    if claims := _SOURCE_CLAIMS.get(reading.adapter):
        claims(reading)


def _source_unit(reading: _Reading) -> dict | None:
    if reading.adapter == "openstax-textbook":
        content = reading.content
        classes = content.get("class", "").split()
        unit_type = ("textbook_section" if "chapter-content-module" in classes else
                     "chapter_introduction" if "introduction" in classes else
                     "preface" if "preface" in classes else
                     "glossary" if content.get("data-uuid-key") == "glossary" else "textbook_page")
        return {"type": unit_type, "scope": "single_source_page",
                "source_page_id": content.get("id"), "chapter_assembly_performed": False,
                "provenance": "OpenStax data-book-content element class/data-uuid-key"}
    if reading.record_title is not None:
        return {"type": "collection_item", "scope": "single_source_page",
                "record_title": reading.record_title,
                "provenance": "Visible title field matching the record heading and quoted prose"}
    return reading.learning.source_unit if reading.learning is not None else None


# ---- Cleaning the chosen body ----

def _drop_controls(reading: _Reading) -> None:
    """Remove menus and form controls; keep the text that a form or label merely wraps."""
    content, adapter = reading.content, reading.adapter
    reading.content_forms_unwrapped = int(reading.scope is not None and reading.scope.tag == "form")
    if adapter == "generic":
        total_text_length = len(_form_visible_text(content))
        for node in list(content.xpath(".//form")):
            if _authored_form(node, total_text_length):
                node.drop_tag()
                reading.content_forms_unwrapped += 1
            else:
                _drop(node)
                reading.noncontent_forms_removed += 1
    for node in list(content.xpath(".//nav|.//footer|.//style|.//noscript|.//input")):
        _drop(node)
    for node in list(content.xpath(".//form")):
        # Read-only bulletin pages often wrap their authored body in a form.
        # Unwrap it instead of deleting its paragraphs, tables and attachments.
        node.drop_tag()
    if adapter == "generic":
        for node in list(content.xpath(".//select|.//textarea")):
            _drop(node)
        for node in list(content.xpath(".//label")):
            node.drop_tag()
    for node in list(content.xpath(".//button")):
        if "video-player-tag" in node.get("class", "").split():
            node.drop_tag()
        elif adapter == "generic" and SPEAKS in node.attrib:
            _button_text(node)
        else:
            node.drop_tree()


def _button_text(button) -> None:
    """Turn a button that carries content into that content."""
    if button.attrib[SPEAKS] == "title":
        for picture in button.xpath(".//svg|.//img"):
            _drop(picture)
    for name in set(button.attrib) - {"id", "lang", "dir", "style"}:
        del button.attrib[name]
    if button.xpath(f"ancestor::*[{_BODY_HEADING}]"):
        button.tag = "span"
    else:
        parts = f"{_BODY_HEADING} or self::p or self::div or self::ul or self::ol or self::table"
        button.tag = "div" if button.xpath(f".//*[{parts}]") else "strong"


def _read_pictures(reading: _Reading):
    content, url, adapter = reading.content, reading.url, reading.adapter
    retained = reading.retained_image_source
    if retained is not None:
        retained = {retained[node]: node for node in content.iter() if node in retained}
    if reading.scope is not None:
        reading.embedded_images = _embedded_image_inventory(
            reading.root, reading.scope, reading.raw, url, retained=retained,
            disclosures=reading.disclosures, image_ordinals=reading.image_ordinals)
    reading.inline_symbols = _preserve_inline_symbols(content) if reading.authored_body else []
    uvu_figures = _uvu_handout_figures(content, url) if adapter == "generic" else {}
    sep = _sep_article_regions(content, url) if adapter == "generic" else None
    sep_prose_marks, sep_figures = (), None
    if sep:
        sep_prose_marks = _prepare_sep_prose(*sep)
        sep_figures = set(sep[0].xpath('.//div[' + _classes("figure") + '][starts-with(@id,"fig")]/img'))
    reading.images, reading.image_count = _images(
        content, url, keep_unknown=(adapter in {"cmu-teaching", "nikl-legacy-article",
                                               "dcs-nurimedia-article", "illinois-pressbooks-chapter"}
                                    or adapter.startswith("mit-ocw")),
        extended_figure_captions=adapter == "springer-nature-full-article",
        authored_captions=uvu_figures,
        sep_figures=sep_figures,
    )
    return uvu_figures, sep_prose_marks, sep_figures


def _read_links(reading: _Reading) -> tuple[list, list, int]:
    """Links and downloads of the page, including literal PDF embeds and a landing page's full text."""
    links, resources, resource_count = _links_and_resources(
        reading.root, reading.resource_root, reading.url, reading.adapter, reading.navigation)
    for embedded in embedded_from_tree(reading.root, reading.url):
        if embedded["url"] not in links and len(links) < MAX_LINKS:
            links.append(embedded["url"])
        if not any(row["url"] == embedded["url"] for row in resources):
            resource_count += 1
            if len(resources) < MAX_RESOURCES:
                resources.append({**embedded, "label": "Embedded PDF (literal source URL)", "type": "pdf",
                                  "downloaded": False, "format_verified": False})
    if reading.scholarly_landing:
        present = {resource["url"] for resource in resources}
        for target in reading.scholarly_landing["full_text_links"]:
            if target not in present:
                resource_count += 1
                if len(resources) < MAX_RESOURCES:
                    resources.append({"url": target, "label": "PDF", "type": "pdf"})
    return links, resources, resource_count


# Adapters whose footnote calls were emitted into the saved Markdown: (marking attribute, local target).
_LOCAL_FOOTNOTES = {
    "nikl-legacy-article": ("data-local-footnote-call", r"#sup_d\d+"),
    "springer-nature-full-article": ("data-local-footnote-call", r"#Fn\d+"),
}


def _resolve_addresses(reading: _Reading) -> None:
    """Resolve real content URLs before preserving merged tables/superscripts as raw HTML.

    Literal source examples inside pre/code must stay unchanged.
    """
    content, url, adapter = reading.content, reading.url, reading.adapter
    local_calls = [rule for rule in (
        _LOCAL_FOOTNOTES.get(adapter),
        ("data-local-learning-call", r"#[\w.:-]{1,180}") if reading.learning else None) if rule]
    for anchor in content.xpath(".//a[@href][not(ancestor::pre or ancestor::code)]"):
        if not reading.navigation.prune_label(anchor):
            continue
        href = anchor.get("href", "")
        # A local target stays local rather than reopening the source's hidden popup.
        if any(anchor.get(mark) == "true" and re.fullmatch(target, href) for mark, target in local_calls):
            continue
        resolved = _absolute_url(href, url, fragment=True) if href.strip() or not reading.authored_body else None
        if resolved:
            anchor.set("href", resolved)
        else:
            anchor.attrib.pop("href", None)
    if reading.authored_body:
        _preserve_block_heading_links(content)
    for image in content.xpath(".//img[not(ancestor::pre or ancestor::code)]"):
        if reading.learning and clld_table_marker(image, adapter):
            continue
        src = (image.get("src") or image.get("data-src") or image.get("data-original")
               or image.get("data-original-src") or "")
        resolved = _absolute_url(src, url) if src.strip() or not reading.authored_body else None
        if resolved:
            image.set("src", resolved)
        else:
            _drop(image)
    for node in list(content.xpath(".//iframe[@src]")):
        if not reading.navigation.allows(node):
            node.attrib.pop("src", None)
            continue
        resolved = _absolute_url(node.get("src", ""), url)
        if resolved and _resource_type(resolved, node.get("title", ""), url, adapter) == "video":
            link = lxml_html.Element("a", href=resolved)
            link.text = "동영상 원문 링크 (영상 미다운로드)"
            link.tail = node.tail
            node.getparent().replace(node, link)


# ---- Writing ----

def _write_markdown(reading: _Reading, uvu_figures, sep_prose_marks, sep_figures) -> None:
    content, url, adapter = reading.content, reading.url, reading.adapter
    authored, learning = reading.authored_body, reading.learning
    chosen = adapter == "generic" and not authored
    arranged = chosen and bool(_unwrap_layout_tables(content))
    if adapter == "generic":
        _separate_adjacent_links(content)
    # Preserve the role of visible links before the choice below thins out an index.
    reading.navigation_only = (adapter == "generic" and not reading.scholarly_landing and html_navigation_only(
        content, pruned_menu=reading.resource_root.find(".//nav") is not None))
    if chosen:
        selection = select_text(
            content, url, root=reading.root, title=reading.title, whole_page=reading.whole_page, arranged=arranged,
            settled=bool(reading.scholarly_landing or reading.research_square_adapter or reading.access_limited
                         or reading.learning_adapter),
        )
        content = selection.content
        if selection.wide:
            reading.selection_warnings.append("본문 하나를 고르기 어려운 화면이라 선택한 영역의 글을 넓게 보존했습니다. 메뉴나 목록 문구가 섞일 수 있습니다.")
        # Only the verified teaching placements carry their pictures into the text.
        for image in list(content.iter("img")):
            if image in uvu_figures:
                image.attrib.pop("title", None)
            else:
                _drop(image)
    if authored or chosen:
        options = RenderOptions(
            document_url=normalize_url(url), clause_lists=reading.recovery_mode == "clauses",
            recovered_tables=reading.recovery_mode == "tables", declared_body=bool(authored),
            prose_marks=sep_prose_marks,
        )
        reading.engine = "markdownify:generic-authored-body" if authored else "markdownify:generic"
    else:
        options = RenderOptions(
            style="springer" if adapter == "springer-nature-full-article" else "source",
            tables="source" if (adapter in {"nikl-legacy-article", "federal-register-document"}
                                or reading.research_square is not None) else
            "html" if learning is not None or adapter == "html-mediawiki" or reading.public_web is not None else "spans",
            semantic_inline_html=learning is not None or adapter == "html-mediawiki",
            transcript_inline_boundaries=adapter in {"stanford-see-transcript", "yale-open-course"},
            escape_literal_link_labels=adapter == "federal-register-document",
            federal_register_prose=adapter == "federal-register-document",
            autolinks=learning is None and adapter != "springer-nature-full-article",
            inline_images=("td", "p") if learning else ("td",), prose_marks=sep_prose_marks,
        )
        reading.engine = "markdownify:" + adapter
    reading.rendered = render_markdown(content, options)


# ---- The page dict ----

_OMISSION_WARNINGS = (
    ("ordinals", "일부 목록 항목이 제외되어 나머지 항목의 번호는 표시하지 않았습니다."),
    ("svg", "인라인 SVG의 기호를 확인할 수 없어 해당 문장·목록 항목·셀을 제외했습니다."),
    ("icon", "뜻을 확인하지 못한 아이콘 자리를 ⟦icon⟧으로 표시했습니다. 표시·미표시나 지원·미지원을 뜻할 수 있습니다."),
)


def _public_web_scope(reading: _Reading) -> str | None:
    return reading.public_web.limited_scope if reading.public_web is not None else None


def _unresolved_research_square(reading: _Reading) -> bool:
    return reading.research_square_adapter is not None and reading.research_square is None


def _is_short(reading: _Reading) -> bool:
    return len(reading.rendered.markdown) < 300


def _incomplete_body(reading: _Reading) -> bool:
    return reading.access_limited or "svg" in reading.omissions


def _warnings(reading: _Reading, answer_markers: list, resource_count: int) -> list[str]:
    rendered = reading.rendered
    warnings = list(reading.selection_warnings)
    warnings.extend(rendered.warnings)
    warnings.extend(reading.decoding_warnings)
    warnings.extend(reading.date_warnings)
    if reading.access_limited:
        warnings.append("저장된 HTML에 흐림 처리 또는 접근 제한 표시가 있어 해당 영역을 본문에서 제외했습니다.")
    warnings.extend(message for key, message in _OMISSION_WARNINGS if key in reading.omissions)
    if reading.adapter == "html-mediawiki":
        warnings.extend(reading.wiki["warnings"])
    public_web_scope = _public_web_scope(reading)
    if public_web_scope == "article_summary":
        warnings.append("저장된 HTML에서 기사 본문을 확인하지 못해 발행처가 표시한 요약만 보존했습니다.")
    elif public_web_scope == "suspect_text_extraction":
        warnings.append("저장된 HTML에서 요청한 본문 단위를 확인하지 못했습니다.")
    if reading.structured_metadata:
        warnings.extend(reading.structured_metadata["warnings"])
    if reading.excelsior_h5p_sources:
        warnings.append("저장된 HTML에 H5P 활동 데이터가 있습니다. 활동 데이터는 파싱하지 않았으며 본문은 정적 수업 텍스트만 포함합니다.")
    elif reading.excelsior_h5p_ids:
        warnings.append("임베드된 H5P 활동은 미확인입니다. 본문은 저장된 정적 수업 텍스트만 포함합니다.")
    if reading.learning_adapter and reading.learning is None:
        warnings.append("발행처 본문 경로와 저장된 문서의 본문·식별 표지가 일치하지 않아 원문 단위를 미확정으로 남겼습니다.")
    if _unresolved_research_square(reading):
        warnings.append("Research Square 버전의 본문·식별 표지를 확인할 수 없어 원문 단위를 미확정으로 남겼습니다.")
    if reading.federal_register:
        warnings.extend(reading.federal_register["warnings"])
    if reading.scholarly_landing:
        if reading.scholarly_landing["full_text_links"]:
            warnings.append("이 HTML은 논문 정보 레코드입니다. 논문 본문은 별도 PDF 링크에서 확인하세요.")
        else:
            warnings.append("이 HTML에는 논문·저널 메타데이터만 포함되어 있습니다.")
    if reading.sapiens and reading.sapiens["author_metadata_conflict"]:
        warnings.append("화면에 표시된 기사 필자와 저자 메타데이터가 다릅니다. 표시된 필자를 사용하고 충돌한 메타데이터를 별도로 보존했습니다.")
    if reading.navigation_only:
        warnings.append("목차·링크·탐색 안내 외에 독립된 본문을 확인하지 못했습니다.")
    if _is_short(reading):
        warnings.append("본문이 짧습니다. 원문이 짧은지, 선택자나 JS 렌더링 때문에 누락됐는지 확인하세요.")
    if rendered.math_count:
        warnings.append("수식 원문을 보존했지만 수식의 의미·정확성과 렌더링은 자동 검증하지 않았습니다.")
    if reading.image_count:
        warnings.append("그림의 주소·대체 텍스트·캡션만 수집했습니다. 이미지를 내려받거나 시각적으로 검토하지 않았습니다.")
    if reading.embedded_images:
        warnings.append("visual_unread: 원문에 내장된 그림의 시각 내용은 읽지 않았습니다. 그림에만 표시된 수치나 조건은 원본을 확인하세요.")
    if any(not image["alt"] and not image["caption"] for image in reading.images):
        warnings.append("설명 없는 이미지 주소가 있습니다. 해당 이미지의 의미는 확인하지 못했습니다.")
    if answer_markers:
        warnings.append("정답·오답 표시는 원문이 제공한 답안 정보이며 사용자의 풀이 결과가 아닙니다.")
    if resource_count > MAX_RESOURCES:
        warnings.append(f"자료 링크는 전체 {resource_count}개 중 {MAX_RESOURCES}개까지 반환합니다.")
    if reading.image_count > MAX_IMAGES:
        warnings.append(f"그림 정보는 전체 {reading.image_count}개 중 {MAX_IMAGES}개까지 반환합니다.")
    return list(dict.fromkeys(warnings))


def _quality(reading: _Reading, script_diagnostics) -> dict:
    rendered = reading.rendered
    _, script_navigation_links, post_forms = script_diagnostics
    return {"method": "heuristic", "status": "needs_review" if reading.scholarly_landing or _is_short(reading) or rendered.math_count or reading.image_count or rendered.tables
            or reading.navigation_only
            or reading.embedded_images
            or reading.source_dates["publication_date_ambiguous"] or reading.source_dates["updated_date_ambiguous"]
            or (reading.federal_register and reading.federal_register["warnings"])
            or (reading.sapiens and reading.sapiens["author_metadata_conflict"])
            or (reading.learning_adapter and reading.learning is None) or _unresolved_research_square(reading)
            or _public_web_scope(reading) or reading.excelsior_h5p_ids or _incomplete_body(reading) or reading.omissions else "extracted",
            "adapter": reading.adapter, "short_content": _is_short(reading), "math_count": rendered.math_count,
            **({"navigation_only": True} if reading.navigation_only else {}),
            "figure_count": reading.image_count, "code_blocks": rendered.code_count,
            "complex_tables": rendered.complex_tables, "preserved_tables": rendered.tables,
            "preserved_math_pre_blocks": rendered.math_pre_count,
            "inline_code_spans": rendered.inline_code_count,
            **({"content_forms_unwrapped": reading.content_forms_unwrapped,
                "noncontent_forms_removed": reading.noncontent_forms_removed} if reading.adapter == "generic" else {}),
            **({"script_navigation_links": script_navigation_links} if script_navigation_links else {}),
            **({"post_forms": post_forms} if post_forms else {}),
            **({"authority_paragraphs": reading.federal_register["authority_paragraph_count"]} if reading.federal_register else {}),
            **({"author_metadata_conflict": reading.sapiens["author_metadata_conflict"]} if reading.sapiens else {}),
            **({"embedded_h5p_read": False} if reading.excelsior_h5p_ids else {}),
            "source_reviewed": False, "html_visibility_revision": HTML_VISIBILITY_REVISION,
            **({"visual_unread": True, "embedded_image_count": reading.embedded_images["embedded_image_count"],
                "embedded_images_omitted": reading.embedded_images["embedded_images_omitted"]} if reading.embedded_images else {}),
            **({"html_source_contract": reading.source_contract} if reading.source_contract else {})}


def _page_dict(reading: _Reading, answer_markers, script_diagnostics, links, resources, resource_count) -> dict:
    rendered, research_square = reading.rendered, reading.research_square
    unresolved_resources = script_diagnostics[0]
    public_web_scope = _public_web_scope(reading)
    source_unit = _source_unit(reading)
    return {
        "title": reading.title, "authors": reading.authors, "published_at": reading.published_at,
        **reading.doi_metadata,
        **({"structured_metadata": reading.structured_metadata} if reading.structured_metadata else {}),
        **({"representation": "html-mediawiki", "source_kind_hint": "wiki_mediawiki",
            "wiki_observations": reading.wiki["observations"]} if reading.adapter == "html-mediawiki" else {}),
        **({"federal_register": reading.federal_register,
            "document_number": reading.federal_register["document_number"],
            "observed_title": reading.federal_register["observed_title"],
            "title_is_fallback": reading.federal_register["observed_title"] is None,
            "title_provenance": reading.federal_register["title_provenance"]}
           if reading.federal_register else {}),
        **({"title_provenance": reading.public_web.title_provenance}
           if reading.public_web is not None and reading.public_web.title_provenance is not None else {}),
        **({"title_provenance": reading.nikl["title_source"],
            "author_provenance": {"source": reading.nikl["author_source"], "raw": reading.nikl["byline"]}
            if reading.nikl["author"] else None} if reading.nikl else {}),
        **({key: value for key, value in reading.sapiens.items() if key not in {"visible_authors", "observed_title"}}
           if reading.sapiens else {}),
        **({"kff_health_news": reading.kff} if reading.kff is not None else {}),
        **(reading.learning.metadata if reading.learning else {}),
        "date_provenance": reading.date_provenance, "markdown": rendered.markdown, "engine": reading.engine,
        **({"research_square": research_square,
            "title_provenance": research_square["title_provenance"],
            "author_provenance": research_square["author_provenance"],
            "identifiers": {"doi": research_square["observed_doi"]},
            "publication_type": "preprint",
            "full_text": research_square["body_status"] == "rendered_article_sections"}
           if research_square is not None else {}),
        **({"full_text": False, "content_scope": "suspect_text_extraction"}
           if (reading.learning_adapter and reading.learning is None) or _unresolved_research_square(reading)
           or _incomplete_body(reading) else {}),
        **({"full_text": False, "content_scope": public_web_scope} if public_web_scope else {}),
        **({"full_text": False, "content_scope": "partial_static_lesson"} if reading.excelsior_h5p_ids else {}),
        **({"embedded_h5p_sources": reading.excelsior_h5p_sources} if reading.excelsior_h5p_sources else {}),
        **({"full_text": False, "content_scope": "abstract_metadata_or_references",
            "scholarly_landing": reading.scholarly_landing} if reading.scholarly_landing else {}),
        **({"abstract": "\n\n".join(reading.scholarly_landing["abstracts"])}
           if reading.scholarly_landing and reading.scholarly_landing["abstracts"] else {}),
        **reading.source_dates,
        "encoding": reading.encoding, "answer_markers": answer_markers[:200],
        **({"source_unit": source_unit} if source_unit is not None else {}),
        "answer_marker_count": len(answer_markers), "answer_markers_truncated": len(answer_markers) > 200,
        "links": links, "resources": resources, "resource_count": resource_count,
        "resources_truncated": resource_count > MAX_RESOURCES,
        **({"unresolved_resources": unresolved_resources} if unresolved_resources else {}),
        **reading.embedded_images,
        **({"inline_symbols": reading.inline_symbols} if reading.inline_symbols else {}),
        "images": reading.images, "image_count": reading.image_count, "images_truncated": reading.image_count > MAX_IMAGES,
        "quality": _quality(reading, script_diagnostics),
        "warnings": _warnings(reading, answer_markers, resource_count),
    }
