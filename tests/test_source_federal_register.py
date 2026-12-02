from copy import deepcopy
from pathlib import Path
import re

import pytest
from lxml import html
from markdownify import markdownify

from local_crawler.source_federal_register import select_federal_register
from local_crawler.extraction import extract_html_page


URL = "https://www.federalregister.gov/documents/full_text/html/2025/01/15/2025-00636.html"


def _source(head="", body="", marker="FR Doc. 2025-00636", filed="1-13-25; 8:45 am"):
    return html.document_fromstring(f'''<html><head>{head}</head><body><div>
      <div class="preamble"><div class="document-headings"><div class="fr-box">
        <div class="fr-seal-block"><p>Document Headings tooltip boilerplate.</p></div>
        <div class="content-block"><h6 class="agency">Department of Commerce</h6>
          <h6 class="sub-agency">Bureau of Industry and Security</h6>
          <ol><li>15 CFR Part 732</li></ol></div></div></div>
        <div id="agency"><h1>AGENCY:</h1><p>Department of Commerce.</p></div>
        <div id="dates"><h1>DATES:</h1><p><em>Effective date:</em> This rule is effective January 13. 2025.</p>
          <p><em>Compliance date:</em> May 15, 2025.</p></div></div>
      <div class="supplemental-info">{body}
        <div class="signature"><p class="signature-name">Signer Name,</p></div></div>
      <div class="end-matter"><p class="frdoc">[<a href="/d/2025-00636">{marker}</a> Filed {filed}]</p>
        <p class="billing-code">BILLING CODE 3510-33-P</p></div>
    </div></body></html>''')


def test_fragment_does_not_invent_title_or_publication_date():
    content, meta = select_federal_register(_source(), URL)
    assert meta["observed_title"] is None
    assert meta["fallback_title"] == "Federal Register document 2025-00636"
    assert meta["published_at"] is None
    assert meta["date_provenance"] is None
    assert meta["publication_date_observations"] == []
    assert meta["document_number"] == "2025-00636"
    assert meta["filing_date_observations"][0]["value"] == "2025-01-13"
    assert meta["filing_date_observations"][0]["timezone"] is None
    assert meta["effective_date_observations"][0]["values"] == ["2025-01-13"]
    assert "May 15, 2025" in meta["dates_section_text"][0]
    assert meta["issuing_agencies"] == ["Department of Commerce", "Bureau of Industry and Security"]
    assert meta["signatories"] == ["Signer Name,"]
    assert len(meta["warnings"]) == 2
    assert "AGENCY:" in content.text_content()


def test_preserves_link_dense_authorities_stars_and_table_order_without_mutating_raw():
    authorities = "".join(f'<p class="authority"><span class="auth-header">Authority:</span> '
                          f'<a href="https://www.govinfo.gov/link/uscode/50/{4801+i}">50 U.S.C. {4801+i}</a>; '
                          f'<a href="/citation/61-FR-58767">61 FR 58767</a>.</p>' for i in range(10))
    root = _source(body=f'<h2>Regulatory text</h2>{authorities}<div class="stars document-markup">* * * * *</div>'
                   '<p>Before<span class="printed-page-inline document-markup">printed page 4544</span> after.</p>'
                   '<table><tr><th rowspan="2">Rule</th><th>Condition</th></tr>'
                   '<tr><td>Actual condition</td></tr></table><p>After table.</p>')
    original = html.tostring(deepcopy(root))
    content, meta = select_federal_register(root, URL)
    assert html.tostring(root) == original
    assert meta["authority_paragraph_count"] == 10
    assert len(content.xpath('.//p[@class="authority"]')) == 10
    assert content.xpath('.//th[@rowspan="2"]')
    rendered = markdownify(html.tostring(content, encoding="unicode"))
    assert rendered.count("Authority:") == 10
    assert all(f"50 U.S.C. {4801+i}" in rendered for i in range(10))
    assert "* * * * *" in content.text_content()
    assert "Before after." in content.text_content()
    assert "Document Headings tooltip" not in rendered
    assert "printed page" not in rendered
    assert "15 CFR Part 732" in rendered
    assert rendered.index("Regulatory text") < rendered.index("50 U.S.C. 4801") < rendered.index("Actual condition") < rendered.index("After table")
    assert "BILLING CODE" in rendered


def test_head_metadata_is_explicit_and_separate_from_filing_and_effective_date():
    root = _source(head='<title>Federal Register :: Framework for Artificial Intelligence Diffusion</title>'
                   '<meta name="citation_publication_date" content="2025-01-15">')
    _, meta = select_federal_register(root, URL)
    assert meta["observed_title"] == "Framework for Artificial Intelligence Diffusion"
    assert meta["title_provenance"]["source"] == "head/title"
    assert meta["published_at"] == "2025-01-15"
    assert meta["date_provenance"]["source"] == "meta:citation_publication_date"
    assert meta["filing_date_observations"][0]["value"] == "2025-01-13"
    assert meta["effective_date_observations"][0]["values"] == ["2025-01-13"]
    assert not meta["warnings"]


def test_conflicting_publication_dates_do_not_select_one():
    root = _source(head='<meta name="citation_publication_date" content="2025-01-15">'
                   '<meta property="article:published_time" content="2025-01-16T08:00:00Z">')
    _, meta = select_federal_register(root, URL)
    assert meta["published_at"] is None
    assert meta["publication_date_ambiguous"] is True
    assert [item["value"] for item in meta["publication_date_observations"]] == ["2025-01-15", "2025-01-16"]


@pytest.mark.parametrize("head", ['<title>AGENCY:</title>', '<title>Federal Register</title>',
                                  '<title>Federal Register ::</title>',
                                  '<meta property="og:title" content="DATES:">'])
def test_generic_section_heading_is_never_the_document_title(head):
    _, meta = select_federal_register(_source(head=head), URL)
    assert meta["observed_title"] is None


def test_invalid_and_generic_dates_are_not_publication_dates():
    _, meta = select_federal_register(_source(head='<meta name="citation_publication_date" content="2025-02-30">'
                                              '<meta name="dc.date" content="2025-01-13">'), URL)
    assert meta["published_at"] is None
    assert len(meta["publication_date_observations"]) == 1
    assert meta["publication_date_observations"][0]["valid"] is False


@pytest.mark.parametrize("value", ["2025-01-15T99:99:99+99:99", "2025-01-15T25:61"])
def test_invalid_full_iso_timestamp_does_not_establish_publication(value):
    _, meta = select_federal_register(_source(head=f'<meta property="article:published_time" content="{value}">'), URL)
    assert meta["published_at"] is None
    assert meta["publication_date_observations"][0]["valid"] is False


@pytest.mark.parametrize("url", [URL.replace("federalregister.gov", "federalregister.gov.evil.test"),
                                 URL.replace("https:", "http:"), URL.replace("2025-00636", "2025-99999"),
                                 URL.replace("full_text/html/", ""), URL.replace(".html", ".txt")])
def test_unrelated_urls_are_not_selected(url):
    assert select_federal_register(_source(), url) is None


@pytest.mark.parametrize("change", ["missing", "wrong-id", "wrong-link", "foreign-link", "duplicate"])
def test_requires_unambiguous_observed_matching_document_identity(change):
    root = _source()
    marker = root.xpath('.//p[@class="frdoc"]')[0]
    if change == "missing":
        marker.getparent().remove(marker)
    elif change == "wrong-id":
        marker[0].text = "FR Doc. 2025-12345"
    elif change == "wrong-link":
        marker[0].set("href", "/d/2025-12345")
    elif change == "foreign-link":
        marker[0].set("href", "https://example.org/d/2025-00636")
    else:
        marker.getparent().append(deepcopy(marker))
    assert select_federal_register(root, URL) is None


def test_marker_link_identity_is_checked_when_prefix_is_outside_anchor():
    root = _source()
    marker = root.xpath('.//p[@class="frdoc"]')[0]
    marker.text = "[FR Doc. "
    marker[0].text = "2025-00636"
    marker[0].set("href", "/d/2025-99999")
    assert select_federal_register(root, URL) is None


@pytest.mark.parametrize(("filed", "expected"), [("12-31-24; 8:45 am", "2024-12-31"),
                                                 ("1-13-2025; 8:45 am", "2025-01-13"),
                                                 ("2-30-25; 8:45 am", None),
                                                 ("1-13-99; 8:45 am", None)])
def test_filing_date_is_explicit_bounded_and_never_publication(filed, expected):
    _, meta = select_federal_register(_source(filed=filed), URL)
    assert meta["filing_date_observations"][0]["value"] == expected
    assert meta["published_at"] is None


def test_unknown_effective_date_stays_raw_and_qualifications_are_retained():
    root = _source()
    node = root.xpath('.//*[@id="dates"]/p')[0]
    node.text = "Effective date: Subject to approval; January 13, 2025, except part 2 on May 15, 2025."
    for child in list(node):
        node.remove(child)
    _, meta = select_federal_register(root, URL)
    observation = meta["effective_date_observations"][0]
    assert observation["values"] == ["2025-01-13", "2025-05-15"]
    assert "Subject to approval" in observation["raw"]
    assert meta["published_at"] is None


def _words_without_markup(text):
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\W", "", text).casefold()


def test_actual_2025_excerpt_preserves_every_authority_and_complex_table():
    raw = (Path(__file__).parent / "fixtures/federal_register_2025_00636_excerpt.html").read_bytes()
    result = extract_html_page(raw, URL)
    source = html.fromstring(raw.decode("utf-8"))
    assert result["engine"] == "markdownify:federal-register-document"
    assert result["title"] == "Federal Register document 2025-00636"
    assert result["observed_title"] is None
    assert result["title_is_fallback"] is True
    assert result["published_at"] is None
    assert result["authors"] == []
    assert result["quality"]["authority_paragraphs"] == 10
    assert result["markdown"].count("Authority:") == 10
    normalized = _words_without_markup(result["markdown"])
    for authority in source.xpath('.//p[@class="authority"]'):
        assert _words_without_markup(authority.text_content()) in normalized
    assert result["quality"]["complex_tables"] == 1
    assert result["quality"]["preserved_tables"] == 1
    assert "<table" in result["markdown"]
    assert 'colspan="2"' in result["markdown"]
    assert "Thea D. Rozman Kendler" in result["markdown"]
    assert "Document headings vary by document type" not in result["markdown"]
    assert "printed page" not in result["markdown"]
    assert "250107-0007" in result["markdown"]
    assert "0694-AJ90" in result["markdown"]
    assert result["publication_date_observations"] == []


def test_actual_2026_fragment_keeps_relative_dates_and_source_signatory_roles():
    raw = (Path(__file__).parent / "fixtures/federal_register_2026_10779.html").read_bytes()
    url = "https://www.federalregister.gov/documents/full_text/html/2026/05/29/2026-10779.html"
    result = extract_html_page(raw, url)
    assert result["title"] == "Federal Register document 2026-10779"
    assert result["observed_title"] is None
    assert result["published_at"] is None
    assert result["publication_date_observations"] == []
    assert result["authors"] == []
    details = result["federal_register"]
    assert details["effective_date_observations"] == []
    assert details["filing_date_observations"][0]["value"] == "2026-05-28"
    assert details["signatories"] == ["Alicia Chambers,"]
    assert "National Institute of Standards and Technology" in details["issuing_agencies"]
    assert "within 60 days of the publication of this notice" in result["markdown"]
    assert "15 U.S.C. 3710a" in result["markdown"]
    assert "Alicia Chambers" in result["markdown"]
    assert result["quality"]["status"] == "needs_review"


def test_integrated_explicit_publication_head_is_not_overridden_by_filing():
    root = _source(head='<title>Framework for Artificial Intelligence Diffusion</title>'
                   '<meta name="citation_publication_date" content="2025-01-15">')
    result = extract_html_page(html.tostring(root), URL)
    assert result["title"] == "Framework for Artificial Intelligence Diffusion"
    assert result["title_is_fallback"] is False
    assert result["published_at"] == "2025-01-15"
    assert result["date_provenance"]["source"] == "meta:citation_publication_date"
    assert result["publication_date_observations"][0]["value"] == "2025-01-15"
