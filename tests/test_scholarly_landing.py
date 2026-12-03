import pytest

from local_crawler.extraction import extract_html_page


ABSTRACT = "We compare two documented experiments and describe their relationship in a short summary."
REFERENCE = "D. Researcher, An independently published item, 2006."
ARTICLE = "The main article describes each procedure and establishes the result with a worked example. " * 9
KOREA = "https://koreascience.or.kr/article/JAKO200807341726997.page"
DUMKA = "https://dumka.philosophy.ua/index.php/fd/article/view/419"
EDINBURGH = "https://www.research.ed.ac.uk/en/publications/example/"
OBJECT = "ba7f2a74-d64b-49f8-b7d8-27cefb002ed9"
ORA = f"https://ora.ox.ac.uk/objects/uuid:{OBJECT}"
DIGITAL = "https://digitalcommons.chapman.edu/psychology_articles/284/"
DIGITAL_FILE = "https://digitalcommons.chapman.edu/cgi/viewcontent.cgi?article=1284&context=psychology_articles"


def _document(body, pdf, *, pdf_key="citation_pdf_url", head=""):
    return (f'<html><head><meta charset="utf-8"><title>Research article</title>'
            f'<meta name="citation_title" content="Original research title">'
            f'<meta name="citation_author" content="A. Researcher">{head}'
            f'<meta name="{pdf_key}" content="{pdf}"></head><body>{body}</body></html>').encode()


def _korea(extra="", switch="N", pdf=None):
    file_path = "/article/JAKO200807341726997.pdf"
    return _document(f"""
    <main><div id="article-view"><div class="contenting">
      <div class="row article-title-row"><h1>Research article</h1></div>
      <div class="row"><div id="content-div"><a href="{file_path}">Download PDF</a></div><div>
        <div class="article-box"><h4 class="article-con-title">Abstract</h4><p>{ABSTRACT}</p>
          <p>원문 초록을 보존합니다.</p></div>
        <div class="article-content">
          <h4 id="full-text-html"><input type="hidden" id="openYn" value="{switch}"></h4>
          <div class="article-box"><h4 class="article-con-title">References</h4><ol><li>{REFERENCE}</li></ol></div>
          {extra}
        </div></div>
      </div>
    </div></div></main>""", pdf or f"https://koreascience.or.kr:443{file_path}")


def _dumka(extra=""):
    return _document(f"""
    <article class="obj_article_details"><h1 class="page_title">Research article</h1><div class="row">
      <div class="main_entry"><section class="item abstract"><h2>Abstract</h2><p>{ABSTRACT}</p></section>
      <section class="item references"><h2>References</h2><div class="value"><p>{REFERENCE}</p></div></section>
      {extra}</div>
      <div class="entry_details"><div class="item galleys">
      <a class="obj_galley_link pdf" href="/index.php/fd/article/view/419/331">PDF</a></div></div>
    </div></article>""", DUMKA.replace("/view/", "/download/") + "/331",
    head='<meta name="generator" content="Open Journal Systems 3.2.1.2">')


def _pure(extra=""):
    path = "/files/9197062/publication.pdf"
    return _document(f"""
    <main id="page-content"><section class="page-section-header-publications-view"><h1>Paper</h1></section>
    <div id="main-content"><div class="publication-content"><h2>Abstract</h2>
      <div class="rendering_researchoutput_abstractportal"><div class="textblock">{ABSTRACT}</div></div>
      <div class="rendering_researchoutput_detailsportal"><table><tr><td>Published</td></tr></table></div>
      {extra}</div><div class="publication-sidebar"><a class="document-link" href="{path}">Download</a></div>
      <section class="publication-projects"><h2>Projects</h2><p>Relevant research projects</p></section>
    </div></main>""", "https://www.research.ed.ac.uk" + path)


def _oxford(extra=""):
    path = f"/objects/uuid:{OBJECT}/files/m" + "a" * 32
    return _document(f"""
    <main><div id="document"><div id="doc_uuid-{OBJECT}"><div class="dl-horizontal dl-invert">
      <section class="details-page-header"><h2>Research article</h2></section>
      <div class="details-block"><div class="details-block-abstract">
      <dl><dt>Abstract:</dt><dd class="blacklight-abstract">{ABSTRACT}</dd></dl></div></div>
      <div id="AccessDocument"><div id="details-download-block">
      <a class="download-full-text-link" href="{path}">Research article.pdf</a></div></div>
      {extra}
    </div></div></div></main>""", "https://ora.ox.ac.uk" + path)


def _digital(extra=""):
    file = DIGITAL_FILE.replace("&", "&amp;")
    return _document(f"""
    <div id="main"><div id="alpha"><div id="title"><h1>Research article</h1></div>
    <div id="abstract"><h2>Abstract</h2><p>{ABSTRACT}</p></div>{extra}</div>
      <div id="display-pdf"><object type="application/pdf" data="{file}#toolbar=0">
      <div id="message">Download using a PDF reader.</div></object></div></div>
    """, file, pdf_key="bepress_citation_pdf_url")


@pytest.mark.parametrize(("source", "build", "template"), [
    (KOREA, _korea, "koreascience_article_record"),
    (DUMKA, _dumka, "dumka_ojs_article_record"),
    (EDINBURGH, _pure, "edinburgh_pure_publication_record"),
    (ORA, _oxford, "oxford_ora_object_record"),
    (DIGITAL, _digital, "chapman_digitalcommons_record"),
])
def test_known_landing_preserves_abstract_metadata_and_exact_file_link(source, build, template):
    page = extract_html_page(build(), source)
    assert page["full_text"] is False
    assert page["content_scope"] == "abstract_metadata_or_references"
    assert ABSTRACT in page["abstract"]
    if source == KOREA:
        assert "원문 초록을 보존합니다." in page["abstract"]
    assert page["title"] == "Original research title"
    assert page["authors"] == ["A. Researcher"]
    assert page["scholarly_landing"]["template"] == template
    pdf, = page["scholarly_landing"]["full_text_links"]
    assert any(resource["type"] == "pdf" and resource["url"] == pdf for resource in page["resources"])
    assert page["resource_count"] == len(page["resources"])
    assert page["markdown"]

    with_body = extract_html_page(build(extra=f"<section><p>{ARTICLE}</p></section>"), source)
    assert "content_scope" not in with_body
    assert "scholarly_landing" not in with_body


def test_korea_html_enabled_or_untrusted_candidate_keeps_scope_unknown():
    enabled = extract_html_page(_korea(switch="Y", extra=f'<div class="fullTextHtml"><p>{ARTICLE}</p></div>'), KOREA)
    assert "content_scope" not in enabled
    assert enabled["markdown"] and "worked example" in enabled["markdown"]
    unrelated = extract_html_page(_korea(pdf="https://example.org/foreign.pdf"), KOREA)
    assert "scholarly_landing" not in unrelated


def test_generic_full_article_and_university_lesson_are_never_landing_records():
    for source in ("https://philosophymindscience.org/index.php/phimisci/article/download/1/2",
                   "https://ocw.mit.edu/courses/sample-course/pages/unit-1/"):
        raw = _document(
            f'<main id="course-content-section"><section class="article-body"><p>{ARTICLE}</p></section></main>',
            "https://example.org/download.pdf",
        )
        result = extract_html_page(raw, source)
        assert "worked example" in result["markdown"]
        assert "content_scope" not in result


def test_msp_legacy_download_is_metadata_with_two_observed_https_pdfs():
    url = "https://msp.org/pjm/1952/2-4/p07.xhtml"
    base = "/pjm/1952/2-4/pjm-v2-n4-p07-"
    raw = _document(f"""
      <table id="masthead-area"><tr><td>Volume 2</td></tr></table>
      <table id="main-area"><tr><td id="activity-area" class="activity-column">
        <a href="{base}s.pdf" class="download-caption">For screen</a>
        <a href="{base}p.pdf" class="download-caption">For printing</a>
      </td><td id="content-area" class="content-column">
        <table><tr><td><a href="{base}s.pdf" class="title">Spectral theory</a></td></tr></table>
        <table class="article"><tr><td>Milestones Published 1952</td></tr></table>
      </td></tr></table><table id="footer-area"><tr><td>Copyright</td></tr></table>
      """, "http://msp.org" + base + "s.pdf",
      head='<meta name="citation_publisher" content="Mathematical Sciences Publishers">')
    result = extract_html_page(raw, url)
    assert result["full_text"] is False
    assert "abstract" not in result
    assert result["scholarly_landing"]["full_text_links"] == [
        "https://msp.org" + base + "s.pdf", "https://msp.org" + base + "p.pdf",
    ]
    with_body = raw.replace(b"</td></tr></table><table id=", f"<p>{ARTICLE}</p></td></tr></table><table id=".encode())
    assert "scholarly_landing" not in extract_html_page(with_body, url)


def test_msp_uses_the_route_volume_issue_and_article_for_all_pdf_candidates():
    source = "https://msp.org/pjm/2026/338-1/p10.xhtml"
    prefix = "/pjm/2026/338-1/"
    screen = prefix + "pjm-v338-n1-p10-s.pdf"
    print_pdf = prefix + "pjm-v338-n1-p10-p.pdf"
    raw = _document(f"""
      <table id="main-area"><tr><td id="activity-area" class="activity-column">
        <a href="{prefix}pjm-v999-n999-p10-s.pdf" class="download-caption">Different volume and issue</a>
        <a href="{prefix}pjm-v338-n2-p10-s.pdf" class="download-caption">Different issue</a>
        <a href="{prefix}pjm-v338-n1-p11-s.pdf" class="download-caption">Different article</a>
        <a href="{screen}" class="download-caption">For screen</a>
        <a href="{print_pdf}" class="download-caption">For printing</a>
      </td><td id="content-area" class="content-column">
        <table><tr><td><a href="{screen}" class="title">Research article</a></td></tr></table>
        <table class="article"><tr><td>Milestones Published 2026</td></tr></table>
      </td></tr></table>
      """, "http://msp.org" + screen,
      head='<meta name="citation_publisher" content="Mathematical Sciences Publishers">')

    result = extract_html_page(raw, source)

    assert result["full_text"] is False
    assert result["scholarly_landing"]["full_text_links"] == [
        "https://msp.org" + screen, "https://msp.org" + print_pdf,
    ]
    wrong_citation = raw.replace(("http://msp.org" + screen).encode(),
                                 ("http://msp.org" + prefix + "pjm-v999-n999-p10-s.pdf").encode())
    assert "scholarly_landing" not in extract_html_page(wrong_citation, source)


def test_phimisci_galley_keeps_body_and_plain_bibliography_text():
    source = "https://philosophymindscience.org/index.php/phimisci/article/download/12/34"
    raw = _document(f"""
      <h1>Research article</h1>
      <div class="article-body"><h2>Results</h2><p>{ARTICLE}</p>
      <h2>References</h2><div id="refs">
      <div class="csl-entry">B. Another (1982). <i>Source work</i>, revised edition.</div>
      <div class="csl-entry">K. Author (1990). <a href="/other">Online citation</a>.</div>
      </div></div>""", "https://example.org/download.pdf")
    result = extract_html_page(raw, source)
    assert result["engine"] == "markdownify:phimisci-html-galley"
    assert "worked example" in result["markdown"]
    assert "B. Another (1982)." in result["markdown"]
    assert "K. Author (1990)." in result["markdown"]
    assert "scholarly_landing" not in result


def test_kagedu_keeps_full_body_and_the_back_references_within_known_journal_dom():
    source = "https://j-kagedu.or.kr/journal/view.php?number=1362"
    raw = _document(f"""
      <div class="wrapper"><nav>Site menu</nav><div id="include_journal">
      <div id="article-front"><h1>Research article</h1><p>Article abstract</p></div>
      <div id="article-body"><div class="section"><h3>Method</h3><p>{ARTICLE}</p>
      <ol><li>Place the reading sheaf beside the printed lesson.</li></ol></div></div>
      <div id="article-back"><div class="ref-list"><h3>References</h3>
      <div class="ref_layer">An author (2025). <i>Use of evidence in reading.</i></div>
      </div></div></div></div>""", "https://example.org/download.pdf")
    result = extract_html_page(raw, source)
    assert result["engine"] == "markdownify:kagedu-journal-article"
    assert "worked example" in result["markdown"]
    assert "Place the reading sheaf" in result["markdown"]
    assert "An author (2025)." in result["markdown"]
    assert "Site menu" not in result["markdown"]
    assert "scholarly_landing" not in result


# --- read_paper full-text evidence gate --------------------------------------------------------

def _gate():
    from local_crawler import scholarly_landing as gate
    return gate


def test_section_headings_recognize_english_and_korean_structure_but_not_abstract():
    gate = _gate()
    text = "## Abstract\n\n1. Introduction\n\n**Materials and Methods**\n\n### 3.1 Results\n\nDISCUSSION\n\n참고문헌\n\nⅡ. 연구방법"
    assert gate.section_headings(text) == ["introduction", "methods", "results", "discussion", "references"]
    assert gate.section_headings("A paragraph that merely mentions the methods used in the results.") == []
    assert "discussion" in gate.section_headings("## Results and Discussion")


def test_gate_accepts_only_with_evidence_and_never_flags_landing_pages_as_full_text():
    gate = _gate()
    body = "word " * 1700  # ~8,500 characters
    sections = "\n\n".join(f"## {name}\n\n" + "text " * 200 for name in
                           ("Introduction", "Methods", "Results", "Discussion"))
    assert gate.assess_fulltext_body({"full_text": True, "markdown": "x"})["evidence"] == "structured_article_body"
    assert gate.assess_fulltext_body({"engine": "x", "markdown": body})["evidence"] == "html_long_body"
    assert gate.assess_fulltext_body({"engine": "x", "markdown": sections})["evidence"] == "html_section_headings"
    short = gate.assess_fulltext_body({"engine": "x", "markdown": "Abstract. " * 130})
    assert short["accepted"] is False and short["reason"] == "insufficient_body_evidence"
    assert short["reviewable"] is False
    pdf = {"engine": "pypdf", "markdown": body[:7000], "page_count": 3}
    assert gate.assess_fulltext_body(pdf)["evidence"] == "pdf_pages_and_text"
    assert gate.assess_fulltext_body({**pdf, "page_count": 1})["accepted"] is False
    assert gate.assess_fulltext_body({"engine": "pypdf", "markdown": sections, "page_count": 1})["evidence"] \
        == "pdf_section_structure"
    # Adapter-recognized landing pages and flagged extractions never pass, even when long.
    landing = gate.assess_fulltext_body({"engine": "x", "markdown": body, "scholarly_landing": {"template": "t"}})
    assert landing["accepted"] is False and landing["kind"] == "metadata_only"
    flagged = gate.assess_fulltext_body({"engine": "pypdf", "markdown": body, "page_count": 5,
                                         "quality": {"body_usable": False}})
    assert flagged["accepted"] is False and flagged["kind"] == "needs_review"
