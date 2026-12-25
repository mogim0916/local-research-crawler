"""Recognize bounded metadata-only scholarly HTML templates before extraction."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urljoin, urlsplit

from .document_formats import is_pdf_extraction
from .network import normalize_url


def _cl(name):
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {name} ')"


def _text(node):
    return " ".join(node.text_content().split())


def _one(node, path):
    matches = node.xpath(path)
    return matches[0] if len(matches) == 1 else None


def _covered(container, regions):
    """Allow named metadata sections and empty layout, leaving extra content open."""
    todo = [container]
    while todo:
        node = todo.pop()
        if node in regions or node.tag in {"script", "style", "link"}:
            continue
        if (node.text or "").strip() or node.tag in {
            "audio", "canvas", "embed", "iframe", "img", "math", "object", "svg", "table", "video",
        }:
            return False
        for child in node:
            if (child.tail or "").strip():
                return False
            todo.append(child)
    return True


def _metas(root, name):
    return [n.get("content") for n in root.xpath("//head/meta[@name and @content]")
            if n.get("name").lower() == name]


def _local_url(base, value):
    try:
        joined = normalize_url(urljoin(base, value))
        source = urlsplit(normalize_url(base))
    except ValueError:
        return None
    target = urlsplit(joined)
    return joined if (target.scheme, target.netloc) == (source.scheme, source.netloc) else None


def _pdf(root, key, url, candidates, matches):
    linked = {resolved for value in candidates if (resolved := _local_url(url, value))}
    return next((resolved for value in _metas(root, key)
                 if (resolved := _local_url(url, value)) in linked and matches(urlsplit(resolved))), None)


def _details(template, region, passages, pdf=None):
    return {"template": template, "source_region": region, "abstracts": list(dict.fromkeys(passages)),
            "full_text_links": [pdf] if pdf else []}


def _koreascience(root, url, path):
    article = _one(root, '//main//*[@id="article-view"]')
    if article is None:
        return None
    content = _one(article, './/div[' + _cl("article-content") + ']')
    if content is None:
        return None
    empty_heading = _one(content, './h4[@id="full-text-html"]')
    if empty_heading is None:
        return None
    html_switch = _one(empty_heading, './input[@id="openYn" and @type="hidden" and @value]')
    if (html_switch is None or html_switch.get("value") not in {"N", ""}
            or not _covered(empty_heading, {html_switch})):
        return None
    regions = set(article.xpath(
        './/div[' + _cl("article-info") + ']|.//div[' + _cl("article-title-row") + ']'
        '|.//div[' + _cl("contenting") + ']/div[' + _cl("row") + ']/div[' + _cl("col-md-12")
        + ']/ul[' + _cl("list-inline") + ']|.//*[@id="content-div"]'
    ))
    regions.add(empty_heading)
    abstracts = []
    for parent, labels in ((content.getparent(), {"Abstract", "Keywords"}),
                           (content, {"References", "Cited by", "Acknowledgement"})):
        for box in parent.xpath('./div[' + _cl("article-box") + ']'):
            heading = _one(box, './h4[' + _cl("article-con-title") + ']')
            label = _text(heading) if heading is not None else ""
            if label not in labels:
                continue
            if label in {"References", "Cited by"}:
                entries = set(box.xpath("./ol|./ul"))
                if not entries or not _covered(box, entries | {heading}):
                    continue
            regions.add(box)
            if label == "Abstract":
                abstracts.extend(_text(p) for p in box.xpath("./p") if _text(p))
    if not abstracts or not _covered(article, regions):
        return None
    pdf = _pdf(root, "citation_pdf_url", url, article.xpath(".//a/@href"),
               lambda target: target.path == path.removesuffix(".page") + ".pdf")
    if not pdf:
        return None
    return _details("koreascience_article_record", "#article-view .article-content", abstracts, pdf) | {
        "source_html_display_switch": html_switch.get("value"),
    }


def _dumka(root, url, path):
    if not any(value.startswith("Open Journal Systems") for value in _metas(root, "generator")):
        return None
    article = _one(root, '//article[' + _cl("obj_article_details") + ']')
    if article is None:
        return None
    regions = set(article.xpath('./h1[' + _cl("page_title") + ']|./h2[' + _cl("subtitle") + ']'))
    abstracts = []
    galley_links = []
    for entry, classes in (
        ("main_entry", {"abstract", "authors", "keywords", "author_bios", "references"}),
        ("entry_details", {"cover_image", "galleys", "irvc_infostat", "published", "citation",
                           "issue", "irvc_metrics_infostat", "copyright"}),
    ):
        for item in article.xpath('./div[' + _cl("row") + ']/div[' + _cl(entry) + ']/*[' + _cl("item") + ']'):
            roles = classes.intersection(item.get("class", "").split())
            if len(roles) != 1:
                continue
            regions.add(item)
            if "abstract" in roles:
                abstracts.extend(_text(p) for p in item.xpath("./p") if _text(p))
            if "galleys" in roles:
                galley_links.extend(item.xpath('.//a[' + _cl("obj_galley_link") + ' and ' + _cl("pdf") + ']/@href'))
    if not abstracts or not _covered(article, regions):
        return None
    view_path = path.rstrip("/")
    galley_ids = set()
    for href in galley_links:
        resolved = _local_url(url, href)
        galley_id = urlsplit(resolved).path.removeprefix(view_path + "/") if resolved else ""
        if re.fullmatch(r"[0-9]+", galley_id):
            galley_ids.add(galley_id)
    download = view_path.replace("/article/view/", "/article/download/") + "/"
    pdf = next((resolved for value in _metas(root, "citation_pdf_url") if (resolved := _local_url(url, value))
                and (linked := urlsplit(resolved)).path.startswith(download)
                and linked.path.removeprefix(download) in galley_ids), None)
    return _details("dumka_ojs_article_record", "article.obj_article_details", abstracts, pdf) if pdf else None


def _edinburgh(root, url):
    main = _one(root, '//main[@id="page-content"]')
    if main is None:
        return None
    content = _one(main, './/div[' + _cl("publication-content") + ']')
    if content is None:
        return None
    abstract = _one(content, './div[' + _cl("rendering_researchoutput_abstractportal") + ']/div[' + _cl("textblock") + ']')
    if abstract is None or not (passage := _text(abstract)):
        return None
    regions = set(main.xpath(
        './/section[' + _cl("page-section-header-publications-view") + ']'
        '|.//div[' + _cl("publication-sidebar") + ']'
        '|.//section[' + _cl("publication-fingerprint") + ' or ' + _cl("publication-projects") + ']'
        '|.//section[' + _cl("publication-cite") + ']'
    ))
    regions.update(content.xpath('./div[' + _cl("rendering_researchoutput_detailsportal") + ']'))
    regions.add(abstract)
    regions.update(heading for heading in content.xpath("./h2") if _text(heading) == "Abstract")
    if not _covered(main, regions):
        return None
    pdf = _pdf(root, "citation_pdf_url", url, main.xpath('.//a[' + _cl("document-link") + ']/@href'),
               lambda target: re.fullmatch(r"/files/[0-9]+/[^/]+\.pdf", target.path, flags=re.IGNORECASE))
    return _details("edinburgh_pure_publication_record", "#main-content .publication-content", [passage], pdf) if pdf else None


def _oxford(root, url, object_id):
    record = _one(root, f'//main//*[@id="document"]/div[@id="doc_uuid-{object_id}"]')
    if record is None:
        return None
    abstract = _one(record, './/dd[' + _cl("blacklight-abstract") + ']')
    if abstract is None or not (passage := _text(abstract)):
        return None
    regions = set(record.xpath(
        './div/section[' + _cl("details-page-header") + ']'
        '|./div/div[@id="Actions" or @id="AccessDocument" or @id="Authors" or @id="BibliographicDetails"'
        ' or @id="ItemDescription" or @id="TermsOfUse" or @id="Metrics" or @id="report-update-section"]'
        '|.//div[' + _cl("details-block-abstract") + ']'
    ))
    for dl in record.xpath('./div/div[' + _cl("details-block") + '][not(@id)]/div/dl'):
        if dl.xpath('./dt[' + _cl("blacklight-host_publication_status")
                    + ' or ' + _cl("blacklight-host_peer_review_status") + ']'):
            regions.add(dl)
    if not _covered(record, regions):
        return None
    pdf_path = "/objects/uuid:" + object_id + "/files/"
    pdf = _pdf(root, "citation_pdf_url", url,
               record.xpath('.//*[@id="details-download-block"]//a[' + _cl("download-full-text-link") + ']/@href'),
               lambda target: bool(re.fullmatch(re.escape(pdf_path) + r"m[a-f0-9]{32}", target.path)))
    return _details("oxford_ora_object_record", "#document .details-block-abstract", [passage], pdf) if pdf else None


def _chapman(root, url, collection):
    main = _one(root, '//div[@id="main"][.//div[@id="alpha"]]')
    if main is None:
        return None
    abstracts = [_text(p) for p in main.xpath('.//*[@id="alpha"]/div[@id="abstract"]/p') if _text(p)]
    if not abstracts:
        return None
    regions = set(main.xpath(
        './div[@id="breadcrumb" or @id="series-header" or @id="beta_7-3"]'
        '|.//*[@id="alpha"]/div[@id="title" or @id="authors" or @id="document_type" or @id="publication_date"'
        ' or @id="abstract" or @id="comments" or @id="recommended_citation" or @id="rights" or @id="distribution_license"]'
    ))
    viewers = main.xpath('./div[@id="display-pdf"]/object[@type="application/pdf" and @data]')
    pdf = _pdf(root, "bepress_citation_pdf_url", url, [node.get("data") for node in viewers],
               lambda target: target.path == "/cgi/viewcontent.cgi"
               and parse_qs(target.query).get("context") == [collection]
               and (articles := parse_qs(target.query).get("article", []))
               and len(articles) == 1 and articles[0].isdecimal())
    for node in viewers:
        if _local_url(url, node.get("data")) != pdf or (node.text or "").strip():
            continue
        fallback = set(node.xpath('./div[@id="message"]'))
        if all(not (child.tail or "").strip() and _covered(child, fallback) for child in node):
            regions.add(node)
    if not pdf or not _covered(main, regions):
        return None
    return _details("chapman_digitalcommons_record", "#main #alpha", abstracts, pdf)


def _msp_pjm(root, url, path, volume, issue, article_code):
    body = _one(root, "//body")
    main = _one(root, '//body/table[@id="main-area"]')
    if body is None or main is None or _metas(root, "citation_publisher") != ["Mathematical Sciences Publishers"]:
        return None
    content = _one(main, './/td[@id="content-area" and ' + _cl("content-column") + ']')
    sidebar = _one(main, './/td[@id="activity-area" and ' + _cl("activity-column") + ']')
    if content is None or sidebar is None:
        return None
    if not _covered(body, set(body.xpath('./table[@id="main-area" or @id="masthead-area" or @id="footer-area"]'))):
        return None
    layout_cells = main.xpath("./tr/td|./tbody/tr/td")
    if any(cell not in {content, sidebar} and _text(cell) for cell in layout_cells):
        return None
    title_link = _one(content, './table//a[' + _cl("title") + ' and @href]')
    if title_link is None or content.xpath(".//p|.//article|.//section|.//figure|.//iframe|.//object"):
        return None
    metadata_tables = {next(title_link.iterancestors("table"))}
    metadata_tables.update(content.xpath('./table[' + _cl("author-contact") + ']'))
    for table in content.xpath('./table[' + _cl("article") + ']'):
        if _text(table).startswith(("Mathematical Subject Classification", "Milestones", "Authors")):
            metadata_tables.add(table)
    if not _covered(content, metadata_tables):
        return None
    article_path = f"{path.rsplit('/', 1)[0]}/pjm-v{volume}-n{issue}-{article_code}"
    pdf_paths = {f"{article_path}-{variant}.pdf" for variant in ("s", "p")}
    destinations = []
    for href in sidebar.xpath('.//a[' + _cl("download-caption") + ']/@href') + [title_link.get("href")]:
        pdf = _local_url(url, href)
        if not pdf:
            continue
        if urlsplit(pdf).path in pdf_paths:
            destinations.append(pdf)
    links = list(dict.fromkeys(destinations))
    # The archival citation meta uses HTTP. Verify its path against the observed
    # same-origin links, whose relative URLs keep the secure source scheme.
    citation_paths = []
    for value in _metas(root, "citation_pdf_url"):
        try:
            parts = urlsplit(value)
        except ValueError:
            continue
        if parts.hostname == "msp.org":
            citation_paths.append(parts.path)
    if not any(urlsplit(link).path in citation_paths for link in links):
        return None
    evidence = _details("msp_pjm_download_record", "#main-area #content-area", [], links[0])
    evidence["full_text_links"] = links
    return evidence


def _article_identity(root, url, doi):
    return ([value.lower() for value in _metas(root, "citation_doi")] == [doi.lower()]
            and [_local_url(url, value) for value in root.xpath('//head/link[@rel="canonical"]/@href')]
            == [normalize_url(url)])


def _springer_pdf_preview(root, url, doi):
    if not _article_identity(root, url, doi):
        return None
    main = _one(root, '//main[@data-track-component="article body"]')
    body = _one(main, './div[' + _cl("c-article-body") + ']') if main is not None else None
    if body is None:
        return None
    abstract = _one(body, './section[@aria-labelledby="Abs1"]//*[@id="Abs1-content"]')
    preview = _one(body, './div[@data-test="cobranding-download"]')
    empty = _one(body, './div[' + _cl("main-content") + ']')
    references = _one(body, './div[@id="MagazineFulltextArticleBodySuffix"]'
                      '/section[@aria-labelledby="Bib1"]')
    if (any(node is None for node in (abstract, preview, empty, references))
            or not _text(abstract) or not _covered(empty, set())
            or not references.xpath('.//ol[' + _cl("c-article-references") + ']/li')
            or not _covered(references.getparent(), {references})):
        return None
    frame = _one(preview, './/section[@aria-labelledby="preview" and ' + _cl("app-pdf-preview") + ']'
                 '//*[@id="preview-content"]/iframe[@title="Article PDF" and @src]')
    if frame is None:
        return None
    pdf = _pdf(root, "citation_pdf_url", url, preview.xpath('.//a[' + _cl("c-pdf-download__link") + ']/@href'),
               lambda target: target.path == f"/content/pdf/{doi}.pdf")
    if not pdf or _local_url(url, frame.get("src")) != pdf:
        return None
    regions = set(body.xpath('./section[@aria-labelledby="inline-recommendations" or '
                             '@aria-labelledby="content-related-subjects" or '
                             '@aria-labelledby="author-information" or @aria-labelledby="article-info" or '
                             '@data-title="Rights and permissions"]'))
    regions.update((abstract.getparent().getparent(), preview, references.getparent()))
    if (not _covered(body, regions)
            or not _covered(main, {body, *main.xpath('./div[' + _cl("c-context-bar") +
                                                     ' or ' + _cl("c-article-header") + ']')})):
        return None
    return _details("springer_article_pdf_preview", "main .c-article-body", [_text(abstract)], pdf)


def _nature_subscription_preview(root, url, path):
    """A Nature preview's references/captions are not the missing article body.

    Check the complete article column, rather than looking for access wording in
    the extracted text: an open article can quote that wording or retain a buybox.
    Unknown sections or additional prose leave the page unclassified.
    """
    canonical = urljoin(url, path)
    doi = "10.1038/" + path.removeprefix("/articles/")
    if not _article_identity(root, canonical, doi):
        return None
    main = _one(root, '//main[@data-track-component="article body"]')
    article = _one(main, './article') if main is not None else None
    body = _one(article, './div[' + _cl("c-article-body") + ']') if article is not None else None
    if body is None:
        return None
    abstract = _one(body, './section[@data-title="Abstract"]')
    abstract_content = (_one(abstract, './div[' + _cl("c-article-section") + ']/div['
                             + _cl("c-article-section__content") + ']') if abstract is not None else None)
    preview = _one(body, './div[' + _cl("c-article-access-provider") + ']')
    notice = _one(preview, './p[@data-test="institution-access-preview"]') if preview is not None else None
    if (abstract_content is None or not _text(abstract_content) or notice is None
            or _text(notice).casefold() != "this is a preview of subscription content, access via your institution"
            or not _covered(preview, {notice})):
        return None
    # These roles contain ancillary content, including potentially very long
    # supplementary captions. A main-text section (even without a standard
    # Introduction/Methods heading) is deliberately absent from the allowlist.
    regions = set(body.xpath(
        './div[@data-test="entitlement-box-main" or @id="lm-nature-buybox-content"'
        ' or @data-test="article-figures" or @data-test="article-recommendations"]'
        '|./nav[' + _cl("c-access-options") + ']'
        '|./section[@aria-labelledby="content-related-subjects"]'
        '|.//section[@data-title="References" or @data-title="Acknowledgements"'
        ' or @data-title="Author information" or @data-title="Ethics declarations"'
        ' or @data-title="Integrated supplementary information" or @data-title="Supplementary information"'
        ' or @data-title="Rights and permissions" or @data-title="About this article"]'
    ))
    regions.update(heading for heading in body.xpath('./h2[@id="access-options"]')
                   if _text(heading) == "Access options")
    regions.update((abstract, preview))
    headers = set(article.xpath('./div[' + _cl("c-article-header") + ']'))
    if (not _covered(body, regions) or not _covered(article, {body, *headers})
            or not _covered(main, {article})):
        return None
    return _details("nature_subscription_preview", "main article .c-article-body", [_text(abstract_content)]) | {
        "body_unavailable_reason": "subscription_preview_without_article_body",
        "body_roles": sorted({node.get("data-title") for node in regions if node.get("data-title")}),
    }


def _reference_global(root, url, doi):
    if not _article_identity(root, url, doi):
        return None
    main = _one(root, '//*[@id="main-content"]')
    tabs = _one(main, './/*[@id="content-tabs"]') if main is not None else None
    if tabs is None:
        return None
    panel = _one(tabs, './div/div[@data-tab-content="true"]')
    if panel is None:
        return None
    heading = _one(panel, './h2[normalize-space()="Abstract"]')
    abstract = _one(panel, './div[' + _cl("html-content") + ']/div[' + _cl("abstract-content") + ']')
    ref_heading = _one(panel, './noscript/div/h2[normalize-space()="References"]')
    refs = _one(panel, './noscript/div/div/ol[./li]')
    if (any(node is None for node in (heading, abstract, ref_heading, refs))
            or not _text(abstract) or not _covered(panel, {heading, abstract, ref_heading, refs})):
        return None
    buttons = tabs.xpath('./div/div/a[starts-with(@id,"tab-button-") and @href]')
    names = [button.get("id").removeprefix("tab-button-") for button in buttons]
    if (set(names) != {"abstract", "preview", "download", "references", "authors", "metrics",
                      "articles-in-this-issue"} or len(names) != 7
            or any(button.get("href") != "?tab=" + name
                   or button.get("aria-expanded") != ("true" if name == "abstract" else "false")
                   for button, name in zip(buttons, names))
            or not _covered(tabs, {panel, *buttons})):
        return None
    layout = _one(tabs, 'ancestor::div[parent::div[@id="main-content"]]')
    if layout is None:
        return None
    breadcrumbs = _one(layout, './div[@role="region"][.//nav[@aria-label="breadcrumb"]]')
    header = _one(layout, './div[@role="region"][.//h1]')
    navigation = _one(layout, './div[@data-product-navigation]')
    journal_metadata = _one(layout, './div[' + _cl("bg-alabaster") + ']')
    if (any(region is None for region in (breadcrumbs, header, navigation, journal_metadata))
            or "https://doi.org/" + doi not in journal_metadata.xpath(".//a/@href")
            or not _covered(main, {tabs, breadcrumbs, header, navigation, journal_metadata})
            or main.xpath('.//h2[not(ancestor::*[@id="content-tabs"])]')
            or any(not _text(node).startswith("© ") for node in
                   main.xpath('.//p[not(ancestor::*[@id="content-tabs"])]'))):
        return None
    # This template advertises a literal PDF URL in citation metadata. The
    # separate download tab navigates within the article.
    pdfs = [value for value in _metas(root, "citation_pdf_url")
            if _local_url(url, value) == value and urlsplit(value).path == f"/download/article/{doi}.pdf"
            and not urlsplit(value).query]
    passages = [_text(p) for p in abstract.xpath("./p") if _text(p)] or [_text(abstract)]
    pdf = pdfs[0] if len(pdfs) == 1 else None
    return _details("reference_global_abstract_tab", "#content-tabs", passages, pdf) | (
        {"pdf_url_provenance": "citation_pdf_url"} if pdf else {})


def _bristol_chapter(root, url):
    if [_local_url(url, value) for value in root.xpath('//head/meta[@property="og:url"]/@content')] != [
            normalize_url(url)]:
        return None
    main = _one(root, '//main[@id="page-content"]')
    if main is None:
        return None
    content = _one(main, './/div[' + _cl("publication-content") + ']')
    citation = _one(main, './/section[' + _cl("publication-cite") + ']')
    details = _one(content, './div[' + _cl("rendering_contributiontobookanthology_detailsportal") + ']'
                   ) if content is not None else None
    if (details is None or citation is None
            or not citation.xpath('.//*[@id="cite-RIS"]') or not citation.xpath('.//*[@id="cite-BIBTEX"]')
            or not _covered(content, {details})):
        return None
    sidebar = _one(main, './/div[' + _cl("publication-sidebar") + ']')
    if sidebar is None:
        return None
    handles = sidebar.xpath('.//ul[' + _cl("handlenet") + ']/li/a/@href')
    if (len(handles) != 1 or handles != _metas(root, "dc.identifier")
            or not re.fullmatch(r"https://hdl\.handle\.net/1983/[a-f0-9-]{36}", handles[0])):
        return None
    regions = {details, sidebar, citation, *main.xpath(
        './div/section[' + _cl("page-section-header-publications-view") + ']'
        '|.//div[' + _cl("share-box") + ']',
    )}
    if not _covered(main, regions):
        return None
    candidates = []
    for value in sidebar.xpath('.//div[' + _cl("electronic-version-link") + ']/a/@href'):
        try:
            target = urlsplit(normalize_url(value))
        except ValueError:
            continue
        if target.hostname == "eis.bris.ac.uk" and target.path.lower().endswith(".pdf"):
            candidates.append({"url": value, "version": "unspecified", "source": "Access to Document"})
    return _details("bristol_pure_chapter_record", "#main-content .publication-content", []) | {
        "record_identifier": handles[0], "candidate_full_text_links": candidates,
    }


def _uinsu_ojs_index(root):
    if (not any(value.startswith("Open Journal Systems 2.") for value in _metas(root, "generator"))
            or _metas(root, "citation_doi") or _metas(root, "citation_title")):
        return None
    content = _one(root, '//body[@id="pkp-common-openJournalSystems"]/div[@id="container"]'
                   '/div[@id="body"]/div[@id="main"]/div[@id="content"]')
    if content is None:
        return None
    description = _one(content, './div[@id="journalDescription"]')
    toc = _one(content, './h3[normalize-space()="Table of Contents"]')
    entries = content.xpath('./table[' + _cl("tocArticle") + '][.//div[' + _cl("tocTitle") + ']/a]')
    headings = [h for h in content.xpath("./h3") if re.match(r"Vol [0-9]+, No [0-9]+", _text(h))]
    if description is None or toc is None or len(headings) != 1 or len(entries) < 2:
        return None
    regions = set(content.xpath('./div[@id="homepageImage" or @id="announcementsHome"'
                                ' or @id="issueDescription" or @id="pageFooter"]'
                                '|./h4[' + _cl("tocSectionTitle") + ']'))
    if not _covered(content, regions | {description, toc, *entries, *headings}):
        return None
    return _details("uinsu_lubb_ojs_journal_index", "#main #content", [])


def classify_scholarly_landing(root, url):
    """Return evidence for recognized metadata HTML; leave other content unclassified."""
    source = urlsplit(url)
    host, path = source.hostname, source.path
    if host not in {"koreascience.or.kr", "www.koreascience.or.kr", "dumka.philosophy.ua",
                    "www.research.ed.ac.uk", "research.ed.ac.uk", "ora.ox.ac.uk",
                    "digitalcommons.chapman.edu", "msp.org", "link.springer.com",
                    "reference-global.com", "research-information.bris.ac.uk", "jurnal.uinsu.ac.id",
                    "www.nature.com", "nature.com"}:
        return None
    # Springer applies data-article-body to the entire column even when it
    # contains a PDF preview and references only. The preview guard separately
    # checks every child of this specific wrapper for a real article body.
    body_marker = '@data-article-body'
    if host == "link.springer.com":
        body_marker += ' and not(@data-article-body="true" and @data-track-component="article body" and ' + (
            _cl("c-article-body") + ' and parent::main[@data-track-component="article body"])')
    if root.xpath('//*[@itemprop="articleBody" or (' + body_marker + ') or @id="article-body" or '
                  + _cl("article-body") + ' or ' + _cl("fullTextHtml") + ']'):
        return None
    if any(re.search(r'["\']articleBody["\']\s*:', node.text or "")
           for node in root.xpath('//script[@type="application/ld+json"]')):
        return None
    if host in {"koreascience.or.kr", "www.koreascience.or.kr"} and re.fullmatch(r"/article/JAKO[0-9]+\.page", path):
        return _koreascience(root, url, path)
    if host == "dumka.philosophy.ua" and re.fullmatch(r"/index\.php/fd/article/view/[0-9]+/?", path):
        return _dumka(root, url, path)
    if host in {"www.research.ed.ac.uk", "research.ed.ac.uk"} and re.fullmatch(r"/(?:en/)?publications/[^/]+/?", path):
        return _edinburgh(root, url)
    if host == "ora.ox.ac.uk" and (match := re.fullmatch(r"/objects/uuid:([a-f0-9-]{36})/?", path)):
        return _oxford(root, url, match[1])
    if host == "digitalcommons.chapman.edu" and (match := re.fullmatch(r"/([a-z0-9_]+)/[0-9]+/?", path)):
        return _chapman(root, url, match[1])
    if host == "msp.org" and (match := re.fullmatch(r"/pjm/[0-9]{4}/([0-9]+)-([0-9]+)/(p[0-9]+)\.xhtml", path)):
        return _msp_pjm(root, url, path, *match.groups())
    if host == "link.springer.com" and not source.query and (
            match := re.fullmatch(r"/article/(10\.1007/[A-Za-z0-9.-]+)", path)):
        return _springer_pdf_preview(root, url, match[1])
    if host in {"www.nature.com", "nature.com"} and re.fullmatch(r"/articles/[A-Za-z0-9.-]+", path):
        return _nature_subscription_preview(root, url, path)
    if host == "reference-global.com" and not source.query and (
            match := re.fullmatch(r"/article/(10\.[0-9]+/[A-Za-z0-9.-]+)", path)):
        return _reference_global(root, url, match[1])
    if host == "research-information.bris.ac.uk" and re.fullmatch(r"/en/publications/[^/]+/?", path):
        return _bristol_chapter(root, url)
    if host == "jurnal.uinsu.ac.id" and path == "/index.php/lubb/index" and not source.query:
        return _uinsu_ojs_index(root)
    return None


# --------------------------------------------------------------------------------------------
# Evidence gate for read_paper: when does extracted text count as the article's full text?
#
# These are conservative, language-light heuristics, not scientific-validity checks. A document
# that does not pass is reported as needs_review/metadata_only, never as a read full text.
# --------------------------------------------------------------------------------------------

# A paginated PDF of at least two pages and ~6,000 characters (about 1,000 words) is longer than
# any abstract plus cover page; cover/abstract-only PDFs measured well below this.
FULLTEXT_PDF_MIN_PAGES = 2
FULLTEXT_PDF_MIN_CHARS = 6000
# A PDF with clear section structure (introduction/methods/results/... lines) needs less text.
FULLTEXT_PDF_STRUCTURE_MIN_SECTIONS = 4
FULLTEXT_PDF_STRUCTURE_MIN_CHARS = 3000
# HTML/plain text: several distinct body-section headings plus a few thousand characters, or a
# very long body. Landing pages (abstract, metadata, related links) measured around 1,000-2,500.
FULLTEXT_HTML_MIN_SECTIONS = 3
FULLTEXT_HTML_SECTION_MIN_CHARS = 3000
FULLTEXT_HTML_MIN_CHARS = 8000
# Text below this is never offered even as an unverified candidate (cover pages, stubs).
FULLTEXT_REVIEWABLE_MIN_CHARS = 3000

# A short page that is a browser check / access-denied screen, not an article (never bypassed).
FULLTEXT_CHALLENGE_MAX_CHARS = 1500
_CHALLENGE_PAGE = re.compile(
    r"checking your browser|just a moment|verify (?:that )?you are (?:a )?human|are you a robot"
    r"|enable javascript and cookies|access denied|request blocked|captcha|attention required",
    re.IGNORECASE)

_NO_BODY_SCOPES = {"abstract_metadata_or_references", "cover_metadata_only",
                   "suspect_text_extraction", "partial_static_lesson"}
_METADATA_SCOPES = {"abstract_metadata_or_references", "cover_metadata_only"}

_SECTION_PATTERNS = {
    "introduction": r"introduction|background|overview|서론|들어가며|들어가는 말|머리말|서 론"
                    r"|연구의 배경|연구 배경|이론적 배경|문제 제기|문제제기",
    "methods": r"methods?|materials? and methods?|methodology|experimental(?: procedures?| section)?"
               r"|study design|procedures?|연구방법|연구 방법|방법|연구 설계|연구설계",
    "results": r"results?|findings|results? and discussion|결과|연구결과|연구 결과|분석 결과|분석결과",
    "discussion": r"discussion|results? and discussion|논의|고찰|논의 및 결론|논의 및 시사점",
    "conclusion": r"conclusions?|concluding remarks|summary and conclusions?|결론|맺음말|끝맺는 말|결론 및 제언",
    "references": r"references?|bibliography|literature cited|works cited|참고문헌|참고 문헌|인용문헌|참고자료",
}
_SECTION_RES = {name: re.compile(pattern, re.IGNORECASE) for name, pattern in _SECTION_PATTERNS.items()}
_NUMBERING = re.compile(r"^(?:[0-9]{1,2}(?:\.[0-9]{1,2})*|[IVXivx]{1,5}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|[가-하]|[A-Z])[.)]?\s+")


def section_headings(markdown: str) -> list[str]:
    """Distinct article-body section kinds found as heading-like lines (English and Korean)."""
    found: list[str] = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if not line or len(line) > 70:
            continue
        line = re.sub(r"^[#>*_\s]+|[*_#:.\s]+$", "", line)
        line = _NUMBERING.sub("", line, count=1).strip()
        if not line:
            continue
        for name, pattern in _SECTION_RES.items():
            if pattern.fullmatch(line):
                if name not in found:
                    found.append(name)
                if name == "results" and re.search(r"discussion", line, re.IGNORECASE) and "discussion" not in found:
                    found.append("discussion")
    return found


def assess_fulltext_body(page: dict) -> dict:
    """Decide whether an extracted page is accepted as the article's full text.

    Returns ``accepted``, ``kind`` (structured/pdf/html when accepted; metadata_only or
    needs_review otherwise), ``evidence`` or ``reason`` (stable code), ``chars``, ``sections`` and
    ``reviewable`` (text that is not a known landing/abstract/cover/suspect page and is long
    enough for a person to inspect). Nothing here changes the text.
    """
    markdown = page.get("markdown") if isinstance(page.get("markdown"), str) else ""
    chars = len(markdown.strip())
    quality = page.get("quality") if isinstance(page.get("quality"), dict) else {}
    scope = page.get("content_scope")
    base = {"chars": chars, "sections": []}
    if page.get("full_text") is True and chars:
        return {**base, "accepted": True, "kind": "structured", "evidence": "structured_article_body",
                "reviewable": True}
    if page.get("scholarly_landing") or scope in _METADATA_SCOPES:
        landing = page.get("scholarly_landing")
        reason = (landing.get("body_unavailable_reason", "landing_or_abstract_page")
                  if isinstance(landing, dict) else "landing_or_abstract_page")
        return {**base, "accepted": False, "kind": "metadata_only",
                "reason": reason, "reviewable": False}
    if page.get("full_text") is False or quality.get("body_usable") is False or scope in _NO_BODY_SCOPES:
        return {**base, "accepted": False, "kind": "needs_review",
                "reason": "extraction_flagged_unusable", "reviewable": False}
    if chars < FULLTEXT_CHALLENGE_MAX_CHARS and _CHALLENGE_PAGE.search(markdown):
        return {**base, "accepted": False, "kind": "needs_review", "reason": "bot_challenge_page",
                "reviewable": False}
    sections = section_headings(markdown)
    base["sections"] = sections
    reviewable = chars >= FULLTEXT_REVIEWABLE_MIN_CHARS
    if is_pdf_extraction(page):
        pages = page.get("page_count") if isinstance(page.get("page_count"), int) else 1
        if pages >= FULLTEXT_PDF_MIN_PAGES and chars >= FULLTEXT_PDF_MIN_CHARS:
            return {**base, "accepted": True, "kind": "pdf", "evidence": "pdf_pages_and_text",
                    "reviewable": True}
        if len(sections) >= FULLTEXT_PDF_STRUCTURE_MIN_SECTIONS and chars >= FULLTEXT_PDF_STRUCTURE_MIN_CHARS:
            return {**base, "accepted": True, "kind": "pdf", "evidence": "pdf_section_structure",
                    "reviewable": True}
        return {**base, "accepted": False, "kind": "needs_review", "reviewable": reviewable,
                "reason": "insufficient_body_evidence", "pages": pages}
    if len(sections) >= FULLTEXT_HTML_MIN_SECTIONS and chars >= FULLTEXT_HTML_SECTION_MIN_CHARS:
        return {**base, "accepted": True, "kind": "html", "evidence": "html_section_headings",
                "reviewable": True}
    if chars >= FULLTEXT_HTML_MIN_CHARS:
        return {**base, "accepted": True, "kind": "html", "evidence": "html_long_body", "reviewable": True}
    return {**base, "accepted": False, "kind": "needs_review", "reviewable": reviewable,
            "reason": "insufficient_body_evidence"}
