"""Article extraction with explicit adapters for educational course materials.

Metadata and quality flags describe observable source markup. They do not claim
that a model has checked the meaning, equations, or pedagogical correctness.
"""

from __future__ import annotations

import copy
import re
from urllib.parse import urlsplit

import trafilatura
from lxml import html as lxml_html

from ._navigation_evidence import html_navigation_only
from .html_body import _authored_body_copy, _prune_generic_body, _prune_recovered_structure
from .html_dom import (
    ExtractionError, MAX_IMAGES, MAX_LINKS, MAX_RESOURCES, _BODY_HEADING, _HEADING_INLINE,
    _REGION_PROSE, _SPACE, _absolute_url, _classes, _drop, _first,
    _form_visible_text, _login_form, _plain_size, _text,
)
from .html_encoding import decode_html as _decode_html, invalid_reference_probe, mark_encoding_limits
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
from .html_visibility import (
    HTML_VISIBILITY_REVISION, _body_access_limited, _body_restricted, _body_visible,
    _check_interstitial, _disclosure_access_limited, _prune_static_html, _public_disclosures, _recovery_restricted, _visible_body_nodes,
)
from .network import normalize_url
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


def extract_html_page(raw: bytes, url: str, *, content_type: str = "") -> dict:
    """Extract readable content while preserving educational links, math and provenance."""
    decoded, encoding_info, decoding_warnings = _decode_html(raw, url, content_type)
    page = _extract_decoded_page(raw, url, decoded, encoding_info.copy(), list(decoding_warnings))
    whole_page = _nearly_empty(page) and FRONT_PAGE.fullmatch(urlsplit(url).path) is not None
    if whole_page:
        try:
            wider = _extract_decoded_page(raw, url, decoded, encoding_info.copy(), list(decoding_warnings),
                                          whole_page=True)
        except ExtractionError:
            wider = page
        whole_page = (wider.get("full_text") is not False
                      and _plain_size(wider["markdown"]) >= max(300, 3 * _plain_size(page["markdown"])))
        if whole_page:
            page = wider
    lost_reference = False
    if not encoding_info["uncertain"] and (probe := invalid_reference_probe(decoded)):
        # Apply exactly the same public-text selection to the diagnostic copy.
        # Never return the copy or substitute its text in the original page.
        try:
            checked = _extract_decoded_page(raw, url, probe, encoding_info.copy(), [], whole_page=whole_page)
            lost_reference = "\ufffd" in checked["markdown"] or "\ufffd" in (checked.get("title") or "")
        except ExtractionError:
            lost_reference = True
    return mark_encoding_limits(page, raw=raw, lost_reference=lost_reference)


def _nearly_empty(page: dict) -> bool:
    """An ordinary page whose chosen region said almost nothing, for no reason we already reported."""
    return (page["quality"].get("adapter") == "generic" and page.get("full_text") is not False
            and _plain_size(page["markdown"]) < _REGION_PROSE)


def _extract_decoded_page(raw, url, decoded, encoding_info, decoding_warnings, *, whole_page=False):
    from .html_tree import parse_decoded_html
    root = parse_decoded_html(decoded)
    if root is None:
        raise ExtractionError("HTML could not be parsed.")
    _check_interstitial(root, url)
    mark_source_tables(root)    # judged before anything is cut away
    pruned = _prune_static_html(root, preserve_gaps=True)
    image_ordinals, script_indices = pruned if pruned is not None else (None, None)
    doi_metadata = _document_doi_metadata(root)
    structured_metadata = extract_structured_metadata(root, script_indices=script_indices)
    wiki_selection = select_wiki_content(root, url)
    if (urlsplit(url).hostname or "").lower() == "journals.plos.org":
        # The thumbnail carousel renders as an empty "Figures" heading; drop only that heading and
        # keep the carousel images so the image inventory (and its "Figure N" alt text) is unchanged.
        for heading in root.xpath('//*[@id="figure-carousel-section"]/h2'):
            heading.drop_tree()
    scholarly_landing = classify_scholarly_landing(root, url)
    navigation = NavigationScope()
    if scholarly_landing:
        _restrict_metadata_downloads(root, url, scholarly_landing, navigation)
    # Trafilatura supplies fallback titles and authors. Publication dates use
    # the source observations below, so the extensive date search is redundant.
    metadata_html = decoded if image_ordinals is None else lxml_html.tostring(root, encoding="unicode")
    try:
        meta = trafilatura.extract_metadata(metadata_html, default_url=url, extensive=False)
    except (ValueError, OverflowError):   # e.g. an impossible time zone in a date the page invented
        meta = None
    titles = _meta_values(root, {"citation_title"})
    title = titles[0][1] if titles else (meta.title if meta and meta.title else url)
    source_contract = html_source_contract(url)
    if source_contract == _GITHUB_BLOB_CONTRACT:
        markdown, quality = _select_github_blob(root, url)
        return _file_wrapper_page(
            title, quality["adapter"], encoding_info,
            decoding_warnings + ([] if markdown else [
                "저장된 GitHub 파일 화면에서 완전한 공개 원문을 확인하지 못했습니다."
            ]),
            scope=quality["source_scope"], markdown=markdown,
            quality={**quality, "html_source_contract": source_contract,
                     "html_visibility_revision": HTML_VISIBILITY_REVISION},
        )
    generated = _select_generated_description(root) if source_contract == _SCRIBD_DOCUMENT_CONTRACT else None
    if generated is not None:
        observed_title, metadata = generated
        warning = ("발행 화면의 AI 설명은 문서 원문이 아니며 메타데이터로 표시됩니다." if metadata else
                   "발행 화면에 AI 설명 표시가 있으나 공개 설명과 문서의 대응을 확인하지 못했습니다.")
        return _file_wrapper_page(
            observed_title or _SPACE.sub(" ", "".join(root.xpath("/html/head/title/text()"))).strip() or url,
            "document-wrapper-metadata", encoding_info,
            [*decoding_warnings, warning],
            scope="generated_description_metadata_only",
            metadata=metadata, quality={"html_source_contract": source_contract,
                                        "html_visibility_revision": HTML_VISIBILITY_REVISION},
        )
    if (urlsplit(url).hostname or "").lower() == "oyc.yale.edu":
        heading = _first(root.xpath('//*[' + _classes("session-full__title") + ']'))
        if heading is not None:
            title = _text(heading)
    if (urlsplit(url).hostname or "").lower() == "see.stanford.edu":
        heading = _first(root.xpath('//*[' + _classes("video-player") + ']//h2'))
        if heading is not None:
            title = _text(heading)
    published_at, date_provenance = _explicit_date(root)
    source_dates = extract_source_dates(root, url)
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
    learning_adapter = learning_template(url)
    learning = select_learning_html(root, url, learning_adapter) if learning_adapter else None
    kff_selection = select_kff_news(root, url)
    kff_metadata = None
    research_square_adapter = research_square_selection = research_square_metadata = None
    if is_research_square_version(url):
        research_square_adapter = "research-square-versioned-article"
        research_square_selection = select_research_square(root, url)
    elif is_research_square_export(url):
        research_square_adapter = "research-square-standalone-export"
        research_square_selection = select_research_square_export(root, url)
    public_web = None
    if research_square_selection is not None:
        content, research_square_metadata = research_square_selection
        _restrict_metadata_downloads(root, url, research_square_metadata, navigation, preprint=True)
        if content is None:
            content = _research_square_metadata_content(research_square_metadata)
            scholarly_landing = {
                "template": research_square_adapter,
                "source_region": "verified version identity",
                "abstracts": [],
                "full_text_links": [item["url"] for item in research_square_metadata["same_version_pdf_candidates"]],
            }
        adapter, resource_root = research_square_adapter, content
    elif learning is not None:
        content = resource_root = learning.content
        adapter = learning.adapter
    elif kff_selection is not None:
        content, kff_metadata = kff_selection
        adapter, resource_root = "kff-health-news-article", content
    elif wiki_selection is not None:
        content = resource_root = wiki_selection["content"]
        adapter = "html-mediawiki"
        headings = _visible_body_nodes(root, "//main//h1[@id='firstHeading']")
        if (len(headings) == 1 and not content.xpath(".//h1")
                and all(_body_visible(node) and node.tag in _HEADING_INLINE
                        for node in headings[0].iterdescendants() if isinstance(node.tag, str))):
            wrapper = lxml_html.Element("div")
            heading = copy.deepcopy(headings[0])
            heading.tail = None
            wrapper.extend((heading, content))
            content = wrapper
    elif (public_web := select_public_web_html(root, url)) is not None:
        content = resource_root = public_web.content
        adapter = public_web.adapter
        if public_web.title is not None:
            title = public_web.title
    else:
        content, adapter, resource_root = _select_content(root, url)
        if whole_page and adapter == "generic" and (body := _first(root.xpath("//body"))) is not None:
            content, resource_root = copy.deepcopy(body), body
    omissions = set()
    authored_body = access_limited = False
    disclosures = None
    scope = recovery_mode = retained_image_source = record_title = None
    if adapter == "generic" and not (scholarly_landing or research_square_adapter):
        blocks = _public_main_blocks(root, resource_root) if pruned is None and not whole_page else None
        if blocks is not None:
            scope, parts = blocks
            # A page-wide guessed byline can belong to the excluded panel.
            # Keep explicit head metadata and the original restriction signal.
            meta = None
            access_limited = any(_body_access_limited(part) for part in (
                resource_root, *resource_root.iterancestors(), *scope,
            ) if isinstance(part.tag, str))
            content = resource_root = lxml_html.Element("div")
            retained_image_source = {}
            for part in parts:
                copied = copy.deepcopy(part)
                copied.tail = None
                content.append(copied)
                if part.find(".//img") is not None:
                    retained_image_source.update(zip(copied.iter(), part.iter(), strict=True))
            if scope.tag == "article":  # Separate heading actions checked by _article_after_tools.
                for link in content.xpath(".//a"):
                    link.drop_tree()
            if not titles and not _meta_values(root, {"og:title", "twitter:title"}):
                labels = root.xpath("./head/title[normalize-space()]") or content.xpath("./h1[normalize-space()]")
                title = _text(labels[0]) if len(labels) == 1 else url
            authored_body = True
        elif (scope := _generic_body_scope(root, resource_root, title)) is not None:
            content, copied_scope = _authored_body_copy(resource_root, scope, title)
            if scope.find(".//details") is not None and scope.find(".//img") is not None:
                retained_image_source = dict(zip(copied_scope.iter(), scope.iter(), strict=True))
            authored_body = True
        else:
            scope, recovery_mode, intro_heading, record_title = _source_structure_scope(
                root, resource_root, title, intact_dom=pruned is None,
            )
            if scope is not None:
                heading_path = []
                while intro_heading is not None and intro_heading is not scope:
                    parent = intro_heading.getparent()
                    heading_path.insert(0, parent.index(intro_heading))
                    intro_heading = parent
                content = copy.deepcopy(scope)
                if scope.xpath(".//img"):
                    retained_image_source = dict(zip(content.iter(), scope.iter(), strict=True))
                _prune_recovered_structure(content, heading_path, omissions)
                if recovery_mode == "tables":
                    for heading in content.xpath(f".//*[{_BODY_HEADING}][hr]"):
                        if not _text(heading):
                            heading.drop_tag()  # A divider is not a section title.
                resource_root = content
                authored_body = True
            else:
                recovery_mode = None
        # Correct the displayed label only after body selection. A breadcrumb
        # does not independently establish that a text should be extracted.
        if not titles and title == "Home":
            title = _breadcrumb_title(root) or title
    if adapter == "generic":
        source_scope = scope if scope is not None else resource_root
        body_ancestry = (content, *source_scope.iterancestors())
        disclosures = _public_disclosures(content, source_scope, authored=authored_body)
        if disclosures is not None and content is not source_scope:
            body_ancestry += (source_scope,)
        if any(_body_restricted(node, authored=authored_body or source_scope.tag == "article")
               or (source_scope.tag == "article" and _recovery_restricted(node))
               or (node.tag == "form" and (_login_form(node) or node.get("role", "").strip().lower() == "search"))
               or (disclosures is not None and _disclosure_access_limited(node)) for node in body_ancestry):
            access_limited = any(_body_access_limited(node)
                                 or (disclosures is not None and _disclosure_access_limited(node))
                                 for node in body_ancestry)
            content = lxml_html.Element("div")
            scope = None
        else:
            access_limited |= _prune_generic_body(
                content, authored=authored_body, disclosures=disclosures, omissions=omissions,
            )
    excelsior_h5p_ids = []
    excelsior_entry = _excelsior_lesson_entry(root, content, resource_root, url) if adapter == "generic" else None
    if excelsior_entry is not None:
        _prepare_excelsior_lesson_paragraphs(excelsior_entry)
        excelsior_h5p_ids = _excelsior_h5p_ids(excelsior_entry)
        if _clean_excelsior_grammar(excelsior_entry, url):
            # Density filtering drops the transcript's final headings when
            # the print panel no longer follows them. Keep source structure.
            adapter, resource_root = "excelsior-grammar-lesson", content
    excelsior_h5p_sources = _excelsior_h5p_sources(root, excelsior_h5p_ids) if excelsior_h5p_ids else []
    federal_register = select_federal_register(root, url)[1] if adapter == "federal-register-document" else None
    sapiens = select_sapiens(root, url)[1] if adapter == "sapiens-article" else None
    nikl = _nikl_header(root, url) if adapter == "nikl-legacy-article" else None
    authors = _authors(root, meta)
    if federal_register:
        title = federal_register["observed_title"] or federal_register["fallback_title"]
        # Agency and signatory are distinct roles, preserved in source metadata.
        authors = []
        published_at = federal_register["published_at"]
        date_provenance = federal_register["date_provenance"]
        source_dates["publication_date_observations"] = federal_register["publication_date_observations"]
        source_dates["publication_date_ambiguous"] = federal_register["publication_date_ambiguous"]
    if sapiens:
        title = sapiens["observed_title"] or title
        authors = sapiens["visible_authors"]
    if kff_metadata is not None:
        title = kff_metadata["observed_title"]
        authors = kff_metadata["visible_authors"]
    if research_square_metadata is not None:
        title = research_square_metadata["observed_title"]
        authors = research_square_metadata["visible_authors"]
        if research_square_adapter == "research-square-standalone-export":
            published_at = date_provenance = None
    if nikl:
        title = nikl["title"]
        if nikl["author"]:
            authors = [nikl["author"]]
    if adapter == "purdue-owl-lesson":
        title = _text(content.xpath('./h1[@id="main-heading"]')[0])
    source_unit = learning.source_unit if learning is not None else None
    if record_title is not None:
        source_unit = {"type": "collection_item", "scope": "single_source_page",
                       "record_title": record_title,
                       "provenance": "Visible title field matching the record heading and quoted prose"}
    if adapter == "openstax-textbook":
        classes = content.get("class", "").split()
        unit_type = ("textbook_section" if "chapter-content-module" in classes else
                     "chapter_introduction" if "introduction" in classes else
                     "preface" if "preface" in classes else
                     "glossary" if content.get("data-uuid-key") == "glossary" else "textbook_page")
        source_unit = {"type": unit_type, "scope": "single_source_page",
                       "source_page_id": content.get("id"), "chapter_assembly_performed": False,
                       "provenance": "OpenStax data-book-content element class/data-uuid-key"}
    answer_markers = _source_answer_markers(content)
    unresolved_resources, script_navigation_links, post_forms = _script_resource_diagnostics(root, navigation)
    content_forms_unwrapped = int(scope is not None and scope.tag == "form")
    noncontent_forms_removed = 0
    if adapter == "generic":
        total_text_length = len(_form_visible_text(content))
        for node in list(content.xpath(".//form")):
            if _authored_form(node, total_text_length):
                node.drop_tag()
                content_forms_unwrapped += 1
            else:
                _drop(node)
                noncontent_forms_removed += 1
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
        node.drop_tag() if "video-player-tag" in node.get("class", "").split() else node.drop_tree()
    if retained_image_source is not None:
        retained_image_source = {retained_image_source[node]: node for node in content.iter()
                                 if node in retained_image_source}
    embedded_images = (_embedded_image_inventory(root, scope, raw, url, retained=retained_image_source,
                                                 disclosures=disclosures,
                                                 image_ordinals=image_ordinals)
                       if scope is not None else {})
    inline_symbols = _preserve_inline_symbols(content) if authored_body else []
    uvu_figures = _uvu_handout_figures(content, url) if adapter == "generic" else {}
    sep = _sep_article_regions(content, url) if adapter == "generic" else None
    sep_prose_marks, sep_figures = (), None
    if sep:
        sep_prose_marks = _prepare_sep_prose(*sep)
        sep_figures = set(sep[0].xpath('.//div[' + _classes("figure") + '][starts-with(@id,"fig")]/img'))
    images, image_count = _images(
        content, url, keep_unknown=(adapter in {"cmu-teaching", "nikl-legacy-article",
                                               "dcs-nurimedia-article", "illinois-pressbooks-chapter"}
                                    or adapter.startswith("mit-ocw")),
        extended_figure_captions=adapter == "springer-nature-full-article",
        authored_captions=uvu_figures,
        sep_figures=sep_figures,
    )
    links, resources, resource_count = _links_and_resources(root, resource_root, url, adapter, navigation)
    for embedded in embedded_from_tree(root, url):
        if embedded["url"] not in links and len(links) < MAX_LINKS:
            links.append(embedded["url"])
        if not any(row["url"] == embedded["url"] for row in resources):
            resource_count += 1
            if len(resources) < MAX_RESOURCES:
                resources.append({**embedded, "label": "Embedded PDF (literal source URL)", "type": "pdf",
                                  "downloaded": False, "format_verified": False})
    if scholarly_landing:
        present = {resource["url"] for resource in resources}
        for target in scholarly_landing["full_text_links"]:
            if target not in present:
                resource_count += 1
                if len(resources) < MAX_RESOURCES:
                    resources.append({"url": target, "label": "PDF", "type": "pdf"})
    # Resolve real content URLs before preserving merged tables/superscripts as
    # raw HTML. Literal source examples inside pre/code must stay unchanged.
    for anchor in content.xpath(".//a[@href][not(ancestor::pre or ancestor::code)]"):
        if not navigation.prune_label(anchor):
            continue
        if (adapter == "nikl-legacy-article" and anchor.get("data-local-footnote-call") == "true"
                and re.fullmatch(r"#sup_d\d+", anchor.get("href", ""))):
            # This target was emitted into the saved Markdown, so the citation
            # must stay local rather than reopen the source's hidden popup.
            continue
        if (learning and anchor.get("data-local-learning-call") == "true"
                and re.fullmatch(r"#[\w.:-]{1,180}", anchor.get("href", ""))):
            continue
        if (adapter == "springer-nature-full-article" and anchor.get("data-local-footnote-call") == "true"
                and re.fullmatch(r"#Fn\d+", anchor.get("href", ""))):
            continue
        href = anchor.get("href", "")
        resolved = _absolute_url(href, url, fragment=True) if href.strip() or not authored_body else None
        if resolved:
            anchor.set("href", resolved)
        else:
            anchor.attrib.pop("href", None)
    if authored_body:
        _preserve_block_heading_links(content)
    for image in content.xpath(".//img[not(ancestor::pre or ancestor::code)]"):
        if learning and clld_table_marker(image, adapter):
            continue
        src = (image.get("src") or image.get("data-src") or image.get("data-original")
               or image.get("data-original-src") or "")
        resolved = _absolute_url(src, url) if src.strip() or not authored_body else None
        if resolved:
            image.set("src", resolved)
        else:
            _drop(image)
    for node in list(content.xpath(".//iframe[@src]")):
        if not navigation.allows(node):
            node.attrib.pop("src", None)
            continue
        resolved = _absolute_url(node.get("src", ""), url)
        if resolved and _resource_type(resolved, node.get("title", ""), url, adapter) == "video":
            link = lxml_html.Element("a", href=resolved)
            link.text = "동영상 원문 링크 (영상 미다운로드)"
            link.tail = node.tail
            node.getparent().replace(node, link)
    chosen = adapter == "generic" and not authored_body
    arranged = chosen and bool(_unwrap_layout_tables(content))
    if adapter == "generic":
        _separate_adjacent_links(content)
    # Preserve the role of visible links before the choice below thins out an index.
    navigation_only = adapter == "generic" and not scholarly_landing and html_navigation_only(
        content, pruned_menu=resource_root.find(".//nav") is not None)
    warnings = []
    if chosen:
        selection = select_text(
            content, url, root=root, title=title, whole_page=whole_page, arranged=arranged,
            settled=bool(scholarly_landing or research_square_adapter or access_limited or learning_adapter),
        )
        content = selection.content
        if selection.wide:
            warnings.append("본문 하나를 고르기 어려운 화면이라 선택한 영역의 글을 넓게 보존했습니다. 메뉴나 목록 문구가 섞일 수 있습니다.")
        # Only the verified teaching placements carry their pictures into the text.
        for image in list(content.iter("img")):
            if image in uvu_figures:
                image.attrib.pop("title", None)
            else:
                _drop(image)
    if authored_body or chosen:
        options = RenderOptions(
            document_url=normalize_url(url), clause_lists=recovery_mode == "clauses",
            recovered_tables=recovery_mode == "tables", declared_body=bool(authored_body), prose_marks=sep_prose_marks,
        )
        engine = "markdownify:generic-authored-body" if authored_body else "markdownify:generic"
    else:
        options = RenderOptions(
            style="springer" if adapter == "springer-nature-full-article" else "source",
            tables="source" if (adapter in {"nikl-legacy-article", "federal-register-document"}
                                or research_square_metadata is not None) else
            "html" if learning is not None or adapter == "html-mediawiki" or public_web is not None else "spans",
            semantic_inline_html=learning is not None or adapter == "html-mediawiki",
            transcript_inline_boundaries=adapter in {"stanford-see-transcript", "yale-open-course"},
            escape_literal_link_labels=adapter == "federal-register-document",
            federal_register_prose=adapter == "federal-register-document",
            autolinks=learning is None and adapter != "springer-nature-full-article",
            inline_images=("td", "p") if learning else ("td",), prose_marks=sep_prose_marks,
        )
        engine = "markdownify:" + adapter
    rendered = render_markdown(content, options)
    markdown = rendered.markdown
    warnings.extend(rendered.warnings)
    warnings.extend(decoding_warnings)
    warnings.extend(date_warnings)
    if access_limited:
        warnings.append("저장된 HTML에 흐림 처리 또는 접근 제한 표시가 있어 해당 영역을 본문에서 제외했습니다.")
    if "ordinals" in omissions:
        warnings.append("일부 목록 항목이 제외되어 나머지 항목의 번호는 표시하지 않았습니다.")
    if "svg" in omissions:
        warnings.append("인라인 SVG의 기호를 확인할 수 없어 해당 문장·목록 항목·셀을 제외했습니다.")
    if "icon" in omissions:
        warnings.append("뜻을 확인하지 못한 아이콘 자리를 ⟦icon⟧으로 표시했습니다. 표시·미표시나 지원·미지원을 뜻할 수 있습니다.")
    incomplete_body = access_limited or "svg" in omissions
    if adapter == "html-mediawiki":
        warnings.extend(wiki_selection["warnings"])
    public_web_scope = public_web.limited_scope if public_web is not None else None
    if public_web_scope == "article_summary":
        warnings.append("저장된 HTML에서 기사 본문을 확인하지 못해 발행처가 표시한 요약만 보존했습니다.")
    elif public_web_scope == "suspect_text_extraction":
        warnings.append("저장된 HTML에서 요청한 본문 단위를 확인하지 못했습니다.")
    if structured_metadata:
        warnings.extend(structured_metadata["warnings"])
    if excelsior_h5p_sources:
        warnings.append("저장된 HTML에 H5P 활동 데이터가 있습니다. 활동 데이터는 파싱하지 않았으며 본문은 정적 수업 텍스트만 포함합니다.")
    elif excelsior_h5p_ids:
        warnings.append("임베드된 H5P 활동은 미확인입니다. 본문은 저장된 정적 수업 텍스트만 포함합니다.")
    if learning_adapter and learning is None:
        warnings.append("발행처 본문 경로와 저장된 문서의 본문·식별 표지가 일치하지 않아 원문 단위를 미확정으로 남겼습니다.")
    unresolved_research_square = research_square_adapter is not None and research_square_metadata is None
    if unresolved_research_square:
        warnings.append("Research Square 버전의 본문·식별 표지를 확인할 수 없어 원문 단위를 미확정으로 남겼습니다.")
    if federal_register:
        warnings.extend(federal_register["warnings"])
    if scholarly_landing:
        if scholarly_landing["full_text_links"]:
            warnings.append("이 HTML은 논문 정보 레코드입니다. 논문 본문은 별도 PDF 링크에서 확인하세요.")
        else:
            warnings.append("이 HTML에는 논문·저널 메타데이터만 포함되어 있습니다.")
    if sapiens and sapiens["author_metadata_conflict"]:
        warnings.append("화면에 표시된 기사 필자와 저자 메타데이터가 다릅니다. 표시된 필자를 사용하고 충돌한 메타데이터를 별도로 보존했습니다.")
    short = len(markdown) < 300
    if navigation_only:
        warnings.append("목차·링크·탐색 안내 외에 독립된 본문을 확인하지 못했습니다.")
    if short:
        warnings.append("본문이 짧습니다. 원문이 짧은지, 선택자나 JS 렌더링 때문에 누락됐는지 확인하세요.")
    if rendered.math_count:
        warnings.append("수식 원문을 보존했지만 수식의 의미·정확성과 렌더링은 자동 검증하지 않았습니다.")
    if image_count:
        warnings.append("그림의 주소·대체 텍스트·캡션만 수집했습니다. 이미지를 내려받거나 시각적으로 검토하지 않았습니다.")
    if embedded_images:
        warnings.append("visual_unread: 원문에 내장된 그림의 시각 내용은 읽지 않았습니다. 그림에만 표시된 수치나 조건은 원본을 확인하세요.")
    if any(not image["alt"] and not image["caption"] for image in images):
        warnings.append("설명 없는 이미지 주소가 있습니다. 해당 이미지의 의미는 확인하지 못했습니다.")
    if answer_markers:
        warnings.append("정답·오답 표시는 원문이 제공한 답안 정보이며 사용자의 풀이 결과가 아닙니다.")
    if resource_count > MAX_RESOURCES:
        warnings.append(f"자료 링크는 전체 {resource_count}개 중 {MAX_RESOURCES}개까지 반환합니다.")
    if image_count > MAX_IMAGES:
        warnings.append(f"그림 정보는 전체 {image_count}개 중 {MAX_IMAGES}개까지 반환합니다.")
    return {
        "title": title, "authors": authors, "published_at": published_at,
        **doi_metadata,
        **({"structured_metadata": structured_metadata} if structured_metadata else {}),
        **({"representation": "html-mediawiki", "source_kind_hint": "wiki_mediawiki",
            "wiki_observations": wiki_selection["observations"]} if adapter == "html-mediawiki" else {}),
        **({"federal_register": federal_register,
            "document_number": federal_register["document_number"],
            "observed_title": federal_register["observed_title"],
            "title_is_fallback": federal_register["observed_title"] is None,
            "title_provenance": federal_register["title_provenance"]}
           if federal_register else {}),
        **({"title_provenance": public_web.title_provenance}
           if public_web is not None and public_web.title_provenance is not None else {}),
        **({"title_provenance": nikl["title_source"],
            "author_provenance": {"source": nikl["author_source"], "raw": nikl["byline"]}
            if nikl["author"] else None} if nikl else {}),
        **({key: value for key, value in sapiens.items() if key not in {"visible_authors", "observed_title"}}
           if sapiens else {}),
        **({"kff_health_news": kff_metadata} if kff_metadata is not None else {}),
        **(learning.metadata if learning else {}),
        "date_provenance": date_provenance, "markdown": markdown, "engine": engine,
        **({"research_square": research_square_metadata,
            "title_provenance": research_square_metadata["title_provenance"],
            "author_provenance": research_square_metadata["author_provenance"],
            "identifiers": {"doi": research_square_metadata["observed_doi"]},
            "publication_type": "preprint",
            "full_text": research_square_metadata["body_status"] == "rendered_article_sections"}
           if research_square_metadata is not None else {}),
        **({"full_text": False, "content_scope": "suspect_text_extraction"}
           if (learning_adapter and learning is None) or unresolved_research_square or incomplete_body else {}),
        **({"full_text": False, "content_scope": public_web_scope} if public_web_scope else {}),
        **({"full_text": False, "content_scope": "partial_static_lesson"} if excelsior_h5p_ids else {}),
        **({"embedded_h5p_sources": excelsior_h5p_sources} if excelsior_h5p_sources else {}),
        **({"full_text": False, "content_scope": "abstract_metadata_or_references",
            "scholarly_landing": scholarly_landing} if scholarly_landing else {}),
        **({"abstract": "\n\n".join(scholarly_landing["abstracts"])}
           if scholarly_landing and scholarly_landing["abstracts"] else {}),
        **source_dates,
        "encoding": encoding_info, "answer_markers": answer_markers[:200],
        **({"source_unit": source_unit} if source_unit is not None else {}),
        "answer_marker_count": len(answer_markers), "answer_markers_truncated": len(answer_markers) > 200,
        "links": links, "resources": resources, "resource_count": resource_count,
        "resources_truncated": resource_count > MAX_RESOURCES,
        **({"unresolved_resources": unresolved_resources} if unresolved_resources else {}),
        **embedded_images,
        **({"inline_symbols": inline_symbols} if inline_symbols else {}),
        "images": images, "image_count": image_count, "images_truncated": image_count > MAX_IMAGES,
        "quality": {"method": "heuristic", "status": "needs_review" if scholarly_landing or short or rendered.math_count or image_count or rendered.tables
                    or navigation_only
                    or embedded_images
                    or source_dates["publication_date_ambiguous"] or source_dates["updated_date_ambiguous"]
                    or (federal_register and federal_register["warnings"])
                    or (sapiens and sapiens["author_metadata_conflict"])
                    or (learning_adapter and learning is None) or unresolved_research_square
                    or public_web_scope or excelsior_h5p_ids or incomplete_body or omissions else "extracted",
                    "adapter": adapter, "short_content": short, "math_count": rendered.math_count,
                    **({"navigation_only": True} if navigation_only else {}),
                    "figure_count": image_count, "code_blocks": rendered.code_count,
                    "complex_tables": rendered.complex_tables, "preserved_tables": rendered.tables,
                    "preserved_math_pre_blocks": rendered.math_pre_count,
                    "inline_code_spans": rendered.inline_code_count,
                    **({"content_forms_unwrapped": content_forms_unwrapped,
                        "noncontent_forms_removed": noncontent_forms_removed} if adapter == "generic" else {}),
                    **({"script_navigation_links": script_navigation_links} if script_navigation_links else {}),
                    **({"post_forms": post_forms} if post_forms else {}),
                    **({"authority_paragraphs": federal_register["authority_paragraph_count"]} if federal_register else {}),
                    **({"author_metadata_conflict": sapiens["author_metadata_conflict"]} if sapiens else {}),
                    **({"embedded_h5p_read": False} if excelsior_h5p_ids else {}),
                    "source_reviewed": False, "html_visibility_revision": HTML_VISIBILITY_REVISION,
                    **({"visual_unread": True, "embedded_image_count": embedded_images["embedded_image_count"],
                        "embedded_images_omitted": embedded_images["embedded_images_omitted"]} if embedded_images else {}),
                    **({"html_source_contract": source_contract} if source_contract else {})},
        "warnings": list(dict.fromkeys(warnings)),
    }
