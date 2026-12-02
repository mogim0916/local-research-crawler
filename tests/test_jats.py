"""Synthetic JATS fixtures: no real article text or copyrighted figures."""

import hashlib
from pathlib import Path
import re

import pytest
from lxml import html
from markdown_it import MarkdownIt

from local_crawler.jats import JatsParseError, extract_jats


SOURCE_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id=PMC123"


def article(meta="", body="<p>Original study prose.</p>", back="", extra="", attrs=""):
    body_xml = "" if body is None else f"<body>{body}</body>"
    return (
        f'<article xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'xmlns:mml="http://www.w3.org/1998/Math/MathML" {attrs}>'
        "<front><journal-meta><journal-title-group>"
        "<journal-title>Synthetic Methods Journal</journal-title>"
        "</journal-title-group></journal-meta><article-meta>"
        "<title-group><article-title>A synthetic study</article-title></title-group>"
        f"{meta}</article-meta></front>{body_xml}<back>{back}</back>{extra}</article>"
    ).encode()


def parse(*args, **kwargs):
    return extract_jats(article(*args, **kwargs), SOURCE_URL)


def test_metadata_is_scoped_to_primary_front_and_not_citations_or_subarticles():
    result = parse(
        meta=(
            '<article-id pub-id-type="doi">10.1234/primary</article-id>'
            '<article-id pub-id-type="pmid">123456</article-id>'
            '<article-id pub-id-type="pmc">PMC123</article-id>'
            '<pub-date pub-type="epub"><year>2024</year><month>2</month>'
            "<day>3</day></pub-date>"
            '<contrib-group><contrib contrib-type="author"><name>'
            "<surname>Researcher</surname><given-names>Ada</given-names>"
            "</name></contrib></contrib-group>"
        ),
        back=(
            '<ref-list><ref id="R1"><element-citation><article-title>Cited title</article-title>'
            "<person-group><name><surname>Cited</surname><given-names>Other</given-names>"
            '</name></person-group><year>1999</year><pub-id pub-id-type="doi">'
            "10.9999/cited</pub-id></element-citation></ref></ref-list>"
        ),
        extra=(
            "<sub-article><front-stub><title-group><article-title>Secondary title</article-title>"
            '</title-group><article-id pub-id-type="doi">10.9999/subarticle</article-id>'
            "</front-stub><body><p>Secondary article prose.</p></body></sub-article>"
        ),
    )
    assert result["engine"] == "jats"
    assert result["title"] == "A synthetic study"
    assert result["authors"] == ["Ada Researcher"]
    assert result["identifiers"]["doi"] == "10.1234/primary"
    assert result["identifiers"]["pmid"] == "123456"
    assert result["identifiers"]["pmc"] == "PMC123"
    assert result["published_at"] == "2024-02-03"
    assert len(result["article_ids"]) == 3


def test_author_roles_affiliation_ids_orcid_and_group_author():
    result = parse(meta=(
        '<contrib-group><contrib contrib-type="author"><name><surname>Researcher</surname>'
        '<given-names>Ada</given-names></name><contrib-id contrib-id-type="orcid">'
        'https://orcid.org/0000-0002-1825-0097</contrib-id>'
        '<xref ref-type="aff" rid="A1 A2">1,2</xref></contrib>'
        '<contrib contrib-type="editor"><name><surname>Editor</surname>'
        '<given-names>Not An Author</given-names></name></contrib>'
        '<contrib><string-name>Robin Writer</string-name></contrib>'
        '<contrib contrib-type="author"><collab>Open Methods Group</collab></contrib>'
        '</contrib-group><aff id="A1"><label>1</label><institution>Example University</institution>'
        '</aff><aff id="A2"><label>2</label>Methods Institute</aff>'
    ))
    assert result["authors"] == ["Ada Researcher", "Robin Writer", "Open Methods Group"]
    detail = next(a for a in result["author_details"] if a["name"] == "Ada Researcher")
    assert detail["affiliation_ids"] == ["A1", "A2"]
    assert detail["orcid"].endswith("0000-0002-1825-0097")
    assert all("Editor" not in name for name in result["authors"])


@pytest.mark.parametrize(
    "date_xml,expected,precision",
    [
        ("<year>2022</year>", "2022", "year"),
        ("<year>2022</year><month>7</month>", "2022-07", "month"),
        ("<year>2022</year><month>7</month><day>8</day>", "2022-07-08", "day"),
    ],
)
def test_publication_date_preserves_partial_precision(date_xml, expected, precision):
    result = parse(meta=f'<pub-date date-type="pub" publication-format="electronic">{date_xml}</pub-date>')
    assert result["published_at"] == expected
    record = next(d for d in result["publication_dates"] if d["value"] == expected)
    assert record["precision"] == precision
    assert record["date_type"] == "pub"
    assert record["format"] == "electronic"
    assert result["date_provenance"]


def test_online_publication_preferred_and_all_publication_dates_retained():
    result = parse(meta=(
        '<pub-date pub-type="ppub"><year>2025</year><month>1</month><day>2</day></pub-date>'
        '<pub-date pub-type="epub" iso-8601-date="2024-12-20">'
        '<year>2024</year><month>12</month><day>20</day></pub-date>'
        '<history><date date-type="received"><year>2023</year></date>'
        '<date date-type="accepted"><year>2024</year><month>3</month></date></history>'
    ))
    assert result["published_at"] == "2024-12-20"
    assert {d["value"] for d in result["publication_dates"]} == {"2025-01-02", "2024-12-20"}


def test_received_accepted_and_copyright_year_are_not_publication_dates():
    result = parse(meta=(
        '<history><date date-type="received"><year>2020</year></date>'
        '<date date-type="accepted"><year>2021</year></date></history>'
        '<pub-history><event><date date-type="accepted" iso-8601-date="2021-01-02">'
        '<year>2021</year></date></event></pub-history>'
        '<permissions><copyright-year>2022</copyright-year></permissions>'
    ))
    assert result["published_at"] is None
    assert result["publication_dates"] == []


def test_abstract_body_and_references_have_separate_headings():
    result = parse(
        meta="<abstract><p>A concise abstract.</p></abstract>",
        body='<sec id="S1"><title>Methods</title><p>Primary body prose.</p></sec>',
        back='<ref-list><ref id="R1"><label>1</label><mixed-citation>Reference only text.</mixed-citation></ref></ref-list>',
    )
    markdown = result["markdown"]
    for heading in ("Abstract", "Body", "References"):
        assert re.search(rf"^#+\s+{heading}\s*$", markdown, flags=re.MULTILINE)
    assert markdown.index("A concise abstract.") < markdown.index("Primary body prose.") < markdown.index("Reference only text.")
    assert result["full_text"] is True
    assert result["content_scope"] == "full_text"
    assert result["body_present"] is True
    assert result["body_paragraph_count"] == 1
    assert result["body_text_chars"] > 0
    assert result["body_hash"]


@pytest.mark.parametrize(
    "meta,body,scope,present",
    [
        ("<abstract><p>Abstract only.</p></abstract>", None, "abstract_only", False),
        ("", None, "metadata_only", False),
        ("", '<fig id="F1"><caption><p>Caption is not primary prose.</p></caption></fig>',
         "body_without_prose", True),
        ("", '<table-wrap id="T1"><caption><p>Table caption.</p></caption>'
         '<table><tr><td>Cell text.</td></tr></table></table-wrap>', "body_without_prose", True),
    ],
)
def test_scope_does_not_mistake_abstract_caption_or_table_for_body(meta, body, scope, present):
    result = parse(meta=meta, body=body)
    assert result["content_scope"] == scope
    assert result["full_text"] is False
    assert result["body_present"] is present
    assert result["body_paragraph_count"] == 0


def test_body_hash_is_stable_and_isolated_from_metadata_and_references():
    base = parse(body="<p>The same primary prose.</p>")
    assert base["quality"]["method"] == "heuristic"
    assert base["quality"]["source_reviewed"] is False
    assert base["quality"]["model_reviewed"] is False
    changed_nonbody = parse(
        meta="<abstract><p>A new abstract.</p></abstract>",
        body="<p>The same primary prose.</p>",
        back='<ref-list><ref id="R2"><mixed-citation>Different reference.</mixed-citation></ref></ref-list>',
    )
    changed_body = parse(body="<p>A changed primary sentence.</p>")
    assert base["body_hash"] == changed_nonbody["body_hash"]
    assert base["body_hash"] != changed_body["body_hash"]
    assert base["body_text_chars"] == changed_nonbody["body_text_chars"]


def test_nested_sections_mixed_content_tails_and_internal_cross_reference_survive():
    result = parse(body=(
        '<sec id="S1"><title>Methods <italic>overview</italic></title>'
        '<p>Before <bold>bold</bold> after <italic>italic</italic> tail '
        '<monospace>variable_name</monospace>; CO<sub>2</sub> and x<sup>2</sup>. '
        'See <xref ref-type="bibr" rid="R1">1</xref>.</p>'
        '<sec id="S1a"><title>Nested procedure</title><p>Nested body prose.</p></sec></sec>'
    ))
    markdown = result["markdown"]
    assert "Before **bold** after *italic* tail" in markdown
    assert chr(96) + "variable_name" + chr(96) in markdown
    assert "<sub>2</sub>" in markdown
    assert "<sup>2</sup>" in markdown
    assert "[1](#R1)" in markdown or '<a href="#R1">1</a>' in markdown
    by_id = {s["id"]: s for s in result["sections"]}
    assert by_id["S1a"]["level"] > by_id["S1"]["level"]
    assert by_id["S1a"]["title"] == "Nested procedure"


def test_reference_identifiers_are_separate_and_have_source_urls():
    result = parse(back=(
        '<ref-list><ref id="R1"><label>1</label><mixed-citation>'
        'Writer R. Synthetic citation. <pub-id pub-id-type="doi">10.1234/reference</pub-id>'
        '<pub-id pub-id-type="pmid">654321</pub-id></mixed-citation></ref></ref-list>'
    ))
    reference = result["references"][0]
    assert reference["id"] == "R1"
    assert reference["label"] == "1"
    assert "Synthetic citation" in reference["text"]
    assert reference["doi"] == "10.1234/reference"
    assert reference["pmid"] == "654321"
    assert reference["source_url"] == "https://doi.org/10.1234/reference"
    assert result["identifiers"].get("doi") is None


def test_figures_preserve_caption_but_do_not_invent_asset_url_from_api_endpoint():
    result = parse(body=(
        '<p>Primary prose before the figure.</p><fig id="F1"><label>Figure 1</label>'
        '<caption><title>Study diagram</title><p>A synthetic labeled diagram.</p></caption>'
        '<graphic xlink:href="example-fig1.jpg"/></fig>'
    ))
    figure = result["figures"][0]
    assert figure["id"] == "F1"
    assert figure["label"] == "Figure 1"
    assert "Study diagram" in figure["caption"]
    assert "synthetic labeled diagram" in figure["caption"]
    assert figure["images"][0]["href"] == "example-fig1.jpg"
    assert figure["images"][0]["url"] is None
    assert figure["visual_meaning_verified"] is False
    assert result["warnings"]
    assert "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/example-fig1.jpg" not in result["markdown"]
    assert result["body_paragraph_count"] == 1


def test_absolute_and_explicit_xml_base_figure_urls_are_resolved():
    result = parse(body=(
        '<p>Primary prose.</p><fig id="F1"><graphic xlink:href="https://example.org/figure.jpg"/></fig>'
        '<fig id="F2" xml:base="https://example.org/assets/"><graphic xlink:href="figure2.jpg"/></fig>'
    ))
    by_id = {figure["id"]: figure for figure in result["figures"]}
    assert by_id["F1"]["images"][0]["url"] == "https://example.org/figure.jpg"
    assert by_id["F2"]["images"][0]["url"] == "https://example.org/assets/figure2.jpg"


def test_nested_figures_in_elife_paragraph_wrappers_keep_captions_targets_and_image_ownership():
    result = parse(body=(
        '<p>See <xref rid="fig1s1" ref-type="fig">the first supplement</xref>.</p>'
        '<fig id="fig1"><label>Figure 1.</label><caption><p>Parent caption.</p></caption>'
        '<graphic xlink:href="parent.jpg"/>'
        '<p><fig id="fig1s1" specific-use="child-fig"><label>Supplement 1.</label>'
        '<caption><title>First child title.</title><p>First child caption.</p></caption>'
        '<graphic xlink:href="child1.jpg"/>'
        '<p><fig id="fig1s1a"><caption><p>Grandchild caption.</p></caption>'
        '<alternatives><graphic xlink:href="grandchild.jpg"/></alternatives></fig></p></fig></p>'
        '<p><fig id="fig1s2" specific-use="child-fig"><label>Supplement 2.</label>'
        '<caption><p>Second child caption.</p></caption>'
        '<graphic xlink:href="child2.jpg"/></fig></p></fig>'
        '<p>Following primary prose.</p>'
    ))
    figures = result["figures"]
    assert [item["id"] for item in figures] == ["fig1", "fig1s1", "fig1s1a", "fig1s2"]
    assert [item["parent_id"] for item in figures] == [None, "fig1", "fig1s1", "fig1"]
    assert [item["child_ids"] for item in figures] == [["fig1s1", "fig1s2"], ["fig1s1a"], [], []]
    assert [[image["href"] for image in item["images"]] for item in figures] == [
        ["parent.jpg"], ["child1.jpg"], ["grandchild.jpg"], ["child2.jpg"]]
    markdown = result["markdown"]
    captions = ["Parent caption.", "First child caption.", "Grandchild caption.", "Second child caption."]
    assert [markdown.index(text) for text in captions] == sorted(markdown.index(text) for text in captions)
    for item in figures:
        assert markdown.count(f'<a id="{item["id"]}"></a>') == 1
        assert item["provenance"].startswith("article/body/fig")
    for caption in captions:
        assert markdown.count(caption) == 1
    assert 'href="#fig1s1"' in markdown
    assert [item["figure_id"] for item in result["images"]] == ["fig1", "fig1s1", "fig1s1a", "fig1s2"]
    assert result["images"][1]["caption"] == "First child title.First child caption."
    assert result["images"][1]["parent_figure_id"] == "fig1"
    assert result["figure_count"] == result["image_count"] == 4
    assert result["body_paragraph_count"] == 2


def test_figure_accessibility_descriptions_and_attribution_are_explicit_source_fields():
    result = parse(body=(
        '<p>Primary study prose.</p><fig id="f1"><label>Figure 1</label>'
        '<caption><p>A brief caption.</p></caption><alt-text>Short description.</alt-text>'
        '<long-desc><p>Detailed timeline: visit one precedes visit two.</p></long-desc>'
        '<graphic xlink:href="timeline.jpg"/><attrib>V1 means visit one.</attrib></fig>'
        '<table-wrap id="t1"><alt-text>Scores grouped by visits.</alt-text>'
        '<table><tr><td>Visit</td><td>Score</td></tr></table></table-wrap>'
    ))
    figure = result["figures"][0]
    assert figure["alt"] == "Short description."
    assert figure["long_description"] == "Detailed timeline: visit one precedes visit two."
    assert figure["attribution"] == "V1 means visit one."
    assert result["markdown"].count(figure["long_description"]) == 1
    assert result["markdown"].count(figure["attribution"]) == 1
    assert result["tables"][0]["alt"] == "Scores grouped by visits."
    assert result["quality"]["visual_content_verified"] is False


@pytest.mark.parametrize("capture_id,pmcid,raw_sha,expected_count", [
    ("exp-cf3853d4bed46129a135", "PMC12014133",
     "d58f168e9de78a1a4dab2e5691181e7ef994859a08d30ed40abdb6f032b86f45", 18),
    ("exp-c8e0f7ab24c61f342e91", "PMC13686618",
     "276b79c8eeb822f91e427477b15acfb02798f5a7654c5c824dc0790e7e54e662", 17),
])
def test_saved_elife_child_figure_regressions(capture_id, pmcid, raw_sha, expected_count):
    """Optional local immutable corpus regression; articles are not test fixtures."""
    from local_crawler.jats import _child, _plain, _tag
    from local_crawler.pmc_fulltext import _safe_envelope, extract_pmc_efetch

    path = Path(__file__).resolve().parents[1] / "data/research-expansion/raw" / f"{capture_id}.xml"
    if not path.is_file():
        pytest.skip("Saved local review article is not distributed with tests.")
    content = path.read_bytes()
    assert hashlib.sha256(content).hexdigest() == raw_sha
    root = _safe_envelope(content)
    source_figures = [node for node in root.iter() if _tag(node) == "fig"
                      and not any(_tag(parent) in {"sub-article", "response"}
                                  for parent in node.iterancestors())]
    url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={pmcid}&rettype=xml&retmode=xml"
    result = extract_pmc_efetch(content, url)
    assert result["figure_count"] == len(source_figures) == expected_count
    assert [fig["id"] for fig in result["figures"]] == [node.get("id") for node in source_figures]
    for source, saved in zip(source_figures, result["figures"], strict=True):
        assert saved["caption"] == _plain(_child(source, "caption"))
        assert result["markdown"].count(f'<a id="{source.get("id")}"></a>') == 1
        own_graphics = [node for node in source.iter() if _tag(node) == "graphic"
                        and next(parent for parent in node.iterancestors() if _tag(parent) == "fig") is source]
        assert [image["href"] for image in saved["images"]] == [
            node.get("{http://www.w3.org/1999/xlink}href") for node in own_graphics]


def test_tables_and_math_preserve_machine_readable_sources_without_visual_claims():
    tex = r"\frac{a+b}{2}"
    result = parse(body=(
        '<p>Primary mathematical discussion.</p>'
        '<table-wrap id="T1"><label>Table 1</label><caption><p>Synthetic values.</p></caption>'
        '<table><thead><tr><th>Variable</th><th>Value</th></tr></thead>'
        '<tbody><tr><td>A</td><td>2</td></tr></tbody></table></table-wrap>'
        f'<disp-formula id="E1"><tex-math>{tex}</tex-math></disp-formula>'
        '<disp-formula id="E2"><mml:math><mml:mi>x</mml:mi><mml:mo>+</mml:mo>'
        '<mml:mn>1</mml:mn></mml:math></disp-formula>'
    ))
    table = result["tables"][0]
    assert table["id"] == "T1"
    assert table["label"] == "Table 1"
    assert table["caption"] == "Synthetic values."
    assert "<table" in table["xml"] and "<th>Variable</th>" in table["xml"]
    assert any(item["source"] == tex for item in result["math"])
    assert any("math" in item["source"] and ">x<" in item["source"] for item in result["math"])
    assert chr(96) * 3 + "xml" in result["markdown"]
    assert tex in result["markdown"]


def test_default_jats_namespace_does_not_hide_body_or_metadata():
    result = parse(attrs='xmlns="https://example.org/jats"', meta='<article-id pub-id-type="doi">10.1234/ns</article-id>')
    assert result["title"] == "A synthetic study"
    assert result["identifiers"]["doi"] == "10.1234/ns"
    assert result["body_paragraph_count"] == 1
    assert result["full_text"] is True


def test_external_doctype_is_inert_and_does_not_need_external_dtd():
    content = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE article SYSTEM "file:///unavailable-and-never-needed/jats.dtd">'
        + article()
    )
    result = extract_jats(content, SOURCE_URL)
    assert result["full_text"] is True
    assert result["title"] == "A synthetic study"


@pytest.mark.parametrize(
    "declaration,body",
    [
        ('<!ENTITY secret SYSTEM "file:///sensitive-document.txt">', "<p>&secret;</p>"),
        ('<!ENTITY expansion "repeated text">', "<p>&expansion;</p>"),
        ('<!ENTITY unused "declared but unused">', "<p>Ordinary text.</p>"),
    ],
)
def test_entity_declarations_are_rejected_even_when_unused(declaration, body):
    content = f"<!DOCTYPE article [{declaration}]>".encode() + article(body=body)
    with pytest.raises(JatsParseError):
        extract_jats(content, SOURCE_URL)


@pytest.mark.parametrize("content", [b"", b"<article>", b"<html><body>Not JATS.</body></html>"])
def test_invalid_or_nonarticle_xml_is_rejected(content):
    with pytest.raises(JatsParseError):
        extract_jats(content, SOURCE_URL)


def test_input_size_limit_is_enforced_before_parsing():
    content = b" " * (10 * 1024 * 1024 + 1) + article()
    with pytest.raises(JatsParseError):
        extract_jats(content, SOURCE_URL)


def test_xml_depth_limit_is_enforced():
    content = article(body="<sec>" * 130 + "<p>Deep text.</p>" + "</sec>" * 130)
    with pytest.raises(JatsParseError):
        extract_jats(content, SOURCE_URL)


def test_xml_node_count_limit_is_enforced():
    content = article(body="<break/>" * 100_001)
    with pytest.raises(JatsParseError):
        extract_jats(content, SOURCE_URL)


def test_article_permissions_do_not_inherit_figure_permissions():
    result = parse(
        meta=(
            '<permissions><copyright-statement>Copyright Synthetic Authors</copyright-statement>'
            '<copyright-year>2024</copyright-year><copyright-holder>Synthetic Authors</copyright-holder>'
            '<license license-type="open-access" xlink:href="https://creativecommons.org/licenses/by/4.0/">'
            '<license-p>Attribution required.</license-p></license></permissions>'
        ),
        body=(
            '<p>Primary prose.</p><fig id="F1"><caption><p>Reused figure.</p></caption>'
            '<permissions><license license-type="restricted" xlink:href="https://example.org/figure-license">'
            '<license-p>Separate figure permission.</license-p></license></permissions></fig>'
        ),
    )
    permissions = result["permissions"]
    assert permissions["copyright_year"] == "2024"
    assert permissions["copyright_holder"] == "Synthetic Authors"
    assert len(permissions["licenses"]) == 1
    assert permissions["licenses"][0]["url"] == "https://creativecommons.org/licenses/by/4.0/"
    assert "Attribution required." in permissions["licenses"][0]["text"]
    assert "figure-license" not in str(permissions)


def test_repeated_article_permissions_preserve_all_licenses():
    result = parse(meta=(
        '<permissions><license xlink:href="https://example.org/license-a">'
        '<license-p>License A.</license-p></license></permissions>'
        '<permissions><license xlink:href="https://example.org/license-b">'
        '<license-p>License B.</license-p></license></permissions>'
    ))
    assert {item["url"] for item in result["permissions"]["licenses"]} == {
        "https://example.org/license-a", "https://example.org/license-b",
    }


def test_ali_license_reference_is_retained_without_inventing_reuse_rights():
    result = parse(meta=(
        '<permissions xmlns:ali="http://www.niso.org/schemas/ali/1.0/">'
        '<ali:free_to_read/><ali:license_ref>https://example.org/reuse-terms</ali:license_ref>'
        '</permissions>'
    ))
    assert any(item["url"] == "https://example.org/reuse-terms"
               for item in result["permissions"]["licenses"])
    free_only = parse(meta=(
        '<permissions xmlns:ali="http://www.niso.org/schemas/ali/1.0/">'
        '<ali:free_to_read/></permissions>'
    ))
    assert free_only["permissions"]["licenses"] == []


def test_literal_html_in_source_is_preserved_as_text_not_active_markdown_html():
    result = parse(body=(
        '<p>A literal &lt;script&gt;alert(1)&lt;/script&gt; example and '
        '&lt;img src="x" onerror="alert(2)"&gt;.</p>'
    ))
    assert "alert(1)" in result["markdown"]
    assert "alert(2)" in result["markdown"]
    assert "<script>" not in result["markdown"]
    assert '<img src="x"' not in result["markdown"]


def test_malicious_external_schemes_and_markdown_labels_do_not_create_active_links():
    result = parse(body=(
        '<p><ext-link xlink:href="javascript:alert(1)">Harmless label</ext-link> '
        '<ext-link xlink:href="https://example.org/safe">text](javascript:alert(2))</ext-link></p>'
        '<fig id="F1"><graphic xlink:href="data:text/html;base64,PHNjcmlwdD4="/></fig>'
    ))
    assert all(url.startswith(("http://", "https://")) for url in result["links"])
    assert result["figures"][0]["images"][0]["url"] is None
    assert not re.search(r"(?<!\\)\]\(javascript:", result["markdown"])
    assert "Harmless label" in result["markdown"]


def test_literal_private_addresses_are_not_public_asset_links():
    result = parse(body=(
        '<p>Primary prose.</p><fig id="F1"><graphic xlink:href="http://127.0.0.1/private"/></fig>'
        '<fig id="F2"><graphic xlink:href="http://169.254.169.254/latest/meta-data/"/></fig>'
    ))
    assert all(image["url"] is None for figure in result["figures"] for image in figure["images"])
    assert not any("127.0.0.1" in url or "169.254.169.254" in url for url in result["links"])


@pytest.mark.parametrize(
    "first_body,second_body",
    [
        (
            '<sec id="S1"><title>First section title</title><p>Unchanged paragraph.</p></sec>',
            '<sec id="S1"><title>Changed section title</title><p>Unchanged paragraph.</p></sec>',
        ),
        (
            '<p>Unchanged paragraph.</p><disp-formula id="E1"><tex-math>x+1</tex-math></disp-formula>',
            '<p>Unchanged paragraph.</p><disp-formula id="E1"><tex-math>x+2</tex-math></disp-formula>',
        ),
        (
            '<p>The expression x<sup>2</sup> is examined.</p>',
            '<p>The expression x<sub>2</sub> is examined.</p>',
        ),
        (
            '<p>Unchanged paragraph.</p><table-wrap><table><tr><td>2</td></tr></table></table-wrap>',
            '<p>Unchanged paragraph.</p><table-wrap><table><tr><td>3</td></tr></table></table-wrap>',
        ),
        (
            '<p>Unchanged paragraph.</p><fig><caption><p>Original caption.</p></caption></fig>',
            '<p>Unchanged paragraph.</p><fig><caption><p>Corrected caption.</p></caption></fig>',
        ),
    ],
)
def test_body_hash_distinguishes_section_and_math_changes(first_body, second_body):
    assert parse(body=first_body)["body_hash"] != parse(body=second_body)["body_hash"]


def test_body_hash_ignores_local_ids_and_block_indentation():
    first = parse(body=(
        '<sec id="first"><title>Methods</title><p>The <bold>same</bold> body prose.</p></sec>'
    ))
    second = parse(body=(
        '\n  <sec id="renumbered">\n    <title>Methods</title>\n'
        '    <p>The <bold>same</bold> body prose.</p>\n  </sec>\n'
    ))
    assert first["body_hash"] == second["body_hash"]


@pytest.mark.parametrize(
    "body",
    [
        '<sec><title>&lt;script&gt;literal-title&lt;/script&gt;</title><p>Body text.</p></sec>',
        '<fig><label>&lt;script&gt;literal-label&lt;/script&gt;</label></fig>',
        '<table-wrap><label>&lt;script&gt;literal-table&lt;/script&gt;</label></table-wrap>',
    ],
)
def test_structural_titles_and_labels_do_not_turn_escaped_source_into_raw_html(body):
    result = parse(body=body)
    assert "<script>" not in result["markdown"]
    assert "literal-" in result["markdown"]


def test_name_alternatives_support_unstructured_names_without_duplicate_variants():
    result = parse(meta=(
        '<contrib-group><contrib contrib-type="author"><name-alternatives>'
        '<string-name>Li Wei</string-name><string-name xml:lang="zh">李伟</string-name>'
        '</name-alternatives></contrib><contrib contrib-type="author"><name>'
        '<given-names>J. D.</given-names><surname>van der Waals</surname><suffix>Jr.</suffix>'
        '</name></contrib><contrib contrib-type="author"><collab-name>'
        'Example Working Group</collab-name></contrib></contrib-group>'
    ))
    assert result["authors"] == ["Li Wei", "J. D. van der Waals Jr.", "Example Working Group"]
    assert len(result["author_details"]) == 3


def test_explicit_eastern_name_style_and_given_only_author_preserve_display_order():
    result = parse(meta=(
        '<contrib-group><contrib contrib-type="author"><name name-style="eastern">'
        '<surname>Zhang</surname><given-names>Wei</given-names></name></contrib>'
        '<contrib contrib-type="author"><name name-style="given-only">'
        '<given-names>Mononym</given-names></name></contrib></contrib-group>'
    ))
    assert result["authors"] == ["Zhang Wei", "Mononym"]


def test_hostile_tex_stays_exact_inside_a_literal_fence():
    source = r"\alpha" + "\n$$\n" + chr(96) * 3 + '\n<img src="x" onerror="alert(1)">'
    escaped_source = source.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    result = parse(body=(
        '<p>Primary mathematical discussion.</p><disp-formula id="E1"><tex-math>'
        + escaped_source + "</tex-math></disp-formula>"
    ))
    assert result["math"][0]["source"] == source
    markdown = result["markdown"]
    opening = next(line for line in markdown.splitlines()
                   if line.startswith(chr(96) * 4) and line.endswith("tex"))
    fence = opening[:-3]
    start = markdown.index(opening) + len(opening) + 1
    end = markdown.index("\n" + fence, start)
    assert markdown[start:end] == source
    assert "<img" not in markdown[:start] + markdown[end:]


def test_publisher_comes_from_primary_journal_metadata_and_preserves_multiple_names():
    content = article(
        back=(
            '<ref-list><ref id="R1"><element-citation><publisher-name>Cited Publisher</publisher-name>'
            '</element-citation></ref></ref-list>'
        ),
        extra=(
            '<sub-article><front><journal-meta><publisher>'
            '<publisher-name>Nested Article Publisher</publisher-name>'
            '</publisher></journal-meta></front></sub-article>'
        ),
    ).replace(
        b"</journal-title-group>",
        b"</journal-title-group><publisher><publisher-name>  Observed &amp; Sons  </publisher-name>"
        b"<publisher-name>Second Press</publisher-name></publisher>",
        1,
    )
    result = extract_jats(content, SOURCE_URL)
    assert result["publisher"] == "Observed & Sons; Second Press"
    assert result["publisher_provenance"] == "article/front/journal-meta/publisher/publisher-name"
    assert "Cited Publisher" not in result["publisher"]
    assert "Nested Article" not in result["publisher"]


def test_missing_primary_publisher_is_unknown_despite_cited_or_nested_publishers():
    result = parse(
        back=(
            '<ref-list><ref id="R1"><mixed-citation><publisher-name>Cited Publisher</publisher-name>'
            '</mixed-citation></ref></ref-list>'
        ),
        extra=(
            '<sub-article><front><journal-meta><publisher>'
            '<publisher-name>Nested Article Publisher</publisher-name>'
            '</publisher></journal-meta></front></sub-article>'
        ),
    )
    assert result["publisher"] is None
    assert result["publisher_provenance"] is None


def test_publisher_location_or_empty_name_does_not_become_publisher():
    content = article().replace(
        b"</journal-title-group>",
        b"</journal-title-group><publisher><publisher-name> \n </publisher-name>"
        b"<publisher-loc>Example City</publisher-loc></publisher>",
        1,
    )
    result = extract_jats(content, SOURCE_URL)
    assert result["publisher"] is None
    assert result["publisher_provenance"] is None


def test_pmc_typed_empty_citation_links_keep_identifiers_without_endpoint_guesses():
    citation = (
        '<ref id="R1"><label>1.</label><mixed-citation>'
        '<named-content content-type="citation-string">Researcher A. Original citation.</named-content>'
        '<ext-link ext-link-type="doi" xlink:href="10.1234/example"/>'
        '<ext-link ext-link-type="pmid" xlink:href="123456"/>'
        '<ext-link ext-link-type="pmcid" xlink:href="PMC123456"/>'
        '<ext-link ext-link-type="google-scholar" '
        'xlink:href="journal=Example&amp;title=Original&amp;doi=10.1234/example&amp;"/>'
        '</mixed-citation></ref>'
    )
    result = parse(body=(
        '<p>Primary prose.</p><sec id="references"><title>References</title>'
        '<sec><ref-list>' + citation + '</ref-list></sec></sec>'
    ))
    reference = result["references"][0]
    assert reference["doi"] == "10.1234/example"
    assert reference["pmid"] == "123456"
    assert reference["pmcid"] == "PMC123456"
    assert reference["source_url"] == "https://doi.org/10.1234/example"
    assert reference["text"] == "Researcher A. Original citation."
    assert reference["provenance"].startswith("article/body/sec")
    assert "/ref-list/ref" in reference["provenance"]
    assert result["markdown"].count("Researcher A. Original citation.") == 1
    records = {item["type"]: item for item in reference["source_links"]}
    assert records["pmid"]["url"] == "https://pubmed.ncbi.nlm.nih.gov/123456/"
    assert records["pmcid"]["url"] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC123456/"
    assert records["google-scholar"]["href"] == "journal=Example&title=Original&doi=10.1234/example&"
    assert records["google-scholar"]["url"] is None
    assert "journal=Example" not in result["markdown"]
    assert not any("/pmc/utils/oa/" in link for link in result["links"])
    assert len(result["references"]) == 1


def test_external_relative_links_require_explicit_xml_base_and_keep_unresolved_href():
    result = parse(body=(
        '<p><ext-link xlink:href="supplement.html">Unresolved supplement</ext-link></p>'
        '<p xml:base="https://example.org/article/"><ext-link xlink:href="supplement.html">'
        'Resolved supplement</ext-link></p>'
        '<p><ext-link xlink:href="https://example.org/absolute">Absolute source</ext-link></p>'
    ))
    records = result["source_links"]
    unresolved = next(item for item in records if item["label"] == "Unresolved supplement")
    resolved = next(item for item in records if item["label"] == "Resolved supplement")
    assert unresolved["href"] == "supplement.html"
    assert unresolved["url"] is None
    assert resolved["url"] == "https://example.org/article/supplement.html"
    assert "https://example.org/absolute" in result["links"]
    assert "Unresolved supplement" in result["markdown"]
    assert not any("/pmc/utils/oa/" in link for link in result["links"])


def test_google_scholar_opaque_query_is_not_relative_even_with_xml_base():
    result = parse(body=(
        '<p xml:base="https://example.org/article/"><ext-link ext-link-type="google-scholar" '
        'xlink:href="journal=Example&amp;title=Original"/></p>'
    ))
    assert result["source_links"][0]["href"] == "journal=Example&title=Original"
    assert result["source_links"][0]["url"] is None
    assert result["links"] == []
    assert "journal=Example" not in result["markdown"]


@pytest.mark.parametrize(
    "kind,raw,identifier,target",
    [
        ("doi", "https://doi.org/10.1234/example", "10.1234/example", "https://doi.org/10.1234/example"),
        ("pmid", "https://pubmed.ncbi.nlm.nih.gov/123456/", "123456", "https://pubmed.ncbi.nlm.nih.gov/123456/"),
        ("pmcid", "https://pmc.ncbi.nlm.nih.gov/articles/PMC123456/", "PMC123456",
         "https://pmc.ncbi.nlm.nih.gov/articles/PMC123456/"),
    ],
)
def test_typed_identifier_urls_are_normalized_without_duplicate_prefixes(kind, raw, identifier, target):
    result = parse(back=(
        '<ref-list><ref id="R1"><mixed-citation>Original reference.'
        f'<ext-link ext-link-type="{kind}" xlink:href="{raw}"/>'
        '</mixed-citation></ref></ref-list>'
    ))
    reference = result["references"][0]
    assert reference[kind] == identifier
    assert reference["source_url"] == target
    assert reference["source_links"][0]["url"] == target


def test_body_hash_excludes_reference_lists_nested_in_body():
    def with_reference(text):
        return (
            '<p>The same primary prose.</p><sec><title>References</title><sec><ref-list>'
            f'<ref id="R1"><mixed-citation>{text}</mixed-citation></ref>'
            '</ref-list></sec></sec>'
        )
    first = parse(body=with_reference("Initial reference."))
    second = parse(body=with_reference("Corrected reference."))
    assert first["references"][0]["text"] != second["references"][0]["text"]
    assert first["body_hash"] == second["body_hash"]
    assert first["body_prose_hash"] == second["body_prose_hash"]


def test_nested_participant_quotes_have_block_boundaries_and_preserve_narration():
    result = parse(body=(
        '<sec><title>Results</title><p id="p0090">Narration before the quotation.'
        '<disp-quote id="dq0005"><p><italic>First participant account.</italic></p></disp-quote>'
        '<disp-quote id="dq0010"><p><italic>Second participant account.</italic></p></disp-quote>'
        'Narration after the quotations.</p></sec>'
    ))
    markdown = result["markdown"]
    assert "Narration before the quotation.\n\n> *First participant account.*" in markdown
    assert re.search(r"^> \*First participant account\.\*$", markdown, re.MULTILINE)
    assert re.search(r"^> \*Second participant account\.\*$", markdown, re.MULTILINE)
    assert re.search(r"> \*Second participant account\.\*\n\nNarration after the quotations\.", markdown)
    assert markdown.count("Narration before the quotation.") == 1
    assert markdown.count("Narration after the quotations.") == 1
    assert ".> " not in markdown


def test_nested_structural_list_starts_a_block_without_swallowing_paragraph_tail():
    result = parse(body=(
        '<p>Steps before the list.<list list-type="bullet">'
        '<list-item><p>First step.</p></list-item><list-item><p>Second step.</p></list-item>'
        '</list>Explanation after the list.</p>'
    ))
    markdown = result["markdown"]
    assert "Steps before the list.\n\n- First step." in markdown
    assert "- Second step.\n\nExplanation after the list." in markdown


def _render_jats_markdown(markdown):
    rendered = MarkdownIt("commonmark", {"html": True}).render(markdown)
    return html.fragment_fromstring(rendered, create_parent=True)


def test_jats_list_mixed_nesting_keeps_trailing_paragraphs():
    result = parse(body=(
        '<list list-type="bullet"><list-item><p>Top bullet.</p>'
        '<list list-type="ordered"><list-item><p>Numbered child.</p>'
        '<list list-type="bullet"><list-item><p>Third-level bullet.</p></list-item></list>'
        '<p>Ending paragraph in numbered child.</p></list-item>'
        '<list-item><p>Second numbered child.</p></list-item></list>'
        '<p>Ending paragraph in top bullet.</p></list-item></list><p>After all lists.</p>'
    ))
    rendered = _render_jats_markdown(result["markdown"])
    parent, = rendered.xpath("./ul/li")
    assert parent.xpath("./p/text()") == ["Top bullet.", "Ending paragraph in top bullet."]
    first, second = parent.xpath("./ol/li")
    assert first.xpath("./p/text()") == ["Numbered child.", "Ending paragraph in numbered child."]
    assert first.xpath("./ul/li/text()") == ["Third-level bullet."]
    assert second.xpath("./p/text()") == ["Second numbered child."]
    assert rendered.xpath("./p/text()") == ["After all lists."]


def test_jats_list_multidigit_ordered_markers_keep_children():
    items = []
    for index in range(1, 101):
        continuation = ""
        if index in {1, 10, 100}:
            continuation = (
                f'<list list-type="order"><list-item><p>Child of item {index}.</p></list-item></list>'
                f"<p>Tail for item {index}.</p>"
            )
        items.append(f"<list-item><p>Item {index}.</p>{continuation}</list-item>")
    markdown = parse(body='<list list-type="order">' + "".join(items) + "</list>")["markdown"]
    rendered = _render_jats_markdown(markdown)
    outer, = rendered.xpath("./ol")
    assert len(outer.xpath("./li")) == 100
    assert len(outer.xpath(".//ol")) == 3
    for index, width in ((1, 3), (10, 4), (100, 5)):
        item, = outer.xpath(f"./li[{index}]")
        assert item.xpath("./p/text()") == [f"Item {index}.", f"Tail for item {index}."]
        assert item.xpath("./ol/li/text()") == [f"Child of item {index}."]
        assert " " * width + f"1. Child of item {index}." in markdown.splitlines()


def test_jats_list_child_only_item_remains_nested():
    result = parse(body=(
        '<list list-type="order"><list-item><list list-type="bullet"><list-item>'
        '<p>Child-only item.</p></list-item></list></list-item></list>'
    ))
    rendered = _render_jats_markdown(result["markdown"])
    assert rendered.xpath("./ol/li/ul/li/text()") == ["Child-only item."]
    assert not rendered.xpath("./ul")


def test_jats_list_keeps_fenced_code_with_following_paragraph():
    result = parse(body=(
        '<list list-type="order"><list-item><p>Example follows.</p>'
        '<code language="python">print(1)\nprint(2)</code><p>After example.</p></list-item></list>'
    ))
    rendered = _render_jats_markdown(result["markdown"])
    parent, = rendered.xpath("./ol/li")
    assert [child.tag for child in parent] == ["p", "pre", "p"]
    assert parent.xpath("./pre/code/text()") == ["print(1)\nprint(2)\n"]
    assert parent.xpath("./p/text()") == ["Example follows.", "After example."]


def test_nested_quote_prose_metrics_count_each_text_once_in_source_order():
    result = parse(body=(
        '<p>Before the quote.<disp-quote><p><italic>Participant account.</italic></p>'
        '</disp-quote>After the quote.</p>'
    ))
    expected = "Before the quote.\n\nParticipant account.\n\nAfter the quote."
    assert result["body_text_chars"] == len(expected)
    assert result["body_prose_hash"] == hashlib.sha256(expected.encode()).hexdigest()
    assert result["body_paragraph_count"] == 2
    assert result["body_source_paragraph_count"] == 2
    assert result["body_prose_segment_count"] == 3
    assert "counted once" in result["body_text_provenance"]


def test_container_paragraph_with_only_nested_quote_is_not_counted_twice():
    result = parse(body="<p><disp-quote><p>Only the participant account.</p></disp-quote></p>")
    expected = "Only the participant account."
    assert result["body_text_chars"] == len(expected)
    assert result["body_prose_hash"] == hashlib.sha256(expected.encode()).hexdigest()
    assert result["body_paragraph_count"] == 1
    assert result["body_source_paragraph_count"] == 2
    assert result["body_prose_segment_count"] == 1


@pytest.mark.parametrize(
    "excluded",
    [
        '<fig><caption><p>Caption is not primary prose.</p></caption></fig>',
        '<table-wrap><caption><p>Table caption.</p></caption><table><tr><td>Cell.</td></tr></table></table-wrap>',
        '<fn><p>Footnote only.</p></fn>',
        '<ref-list><ref><mixed-citation><p>Citation only.</p></mixed-citation></ref></ref-list>',
    ],
)
def test_nested_excluded_subtrees_cannot_create_a_false_full_text_body(excluded):
    result = parse(body=f"<p>{excluded}</p>")
    assert result["full_text"] is False
    assert result["content_scope"] == "body_without_prose"
    assert result["body_text_chars"] == 0
    assert result["body_prose_hash"] is None
    assert result["body_paragraph_count"] == 0
    assert result["body_source_paragraph_count"] == 2


def test_primary_prose_excludes_nested_caption_and_preserves_following_tail():
    result = parse(body=(
        '<p>Before the figure.<fig><caption><p>Separate image caption.</p></caption></fig>'
        'After the figure.</p>'
    ))
    expected = "Before the figure.\n\nAfter the figure."
    assert result["body_text_chars"] == len(expected)
    assert result["body_prose_hash"] == hashlib.sha256(expected.encode()).hexdigest()
    assert result["body_paragraph_count"] == 1
    assert result["body_source_paragraph_count"] == 2
    assert "Separate image caption." in result["markdown"]


def _synthetic_citation_display(text):
    # Fixtures use simple labels and targets: ignore Markdown link syntax when
    # checking visible spacing between identifiers, rather than demanding one
    # particular link/plain-text representation.
    return re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)


def _synthetic_identifier(kind, value, representation):
    if representation == "ext-link":
        return f'<ext-link ext-link-type="{kind}" xlink:href="{value}">{value}</ext-link>'
    return f'<pub-id pub-id-type="{kind}">{value}</pub-id>'


@pytest.mark.parametrize("representations", [
    ("pub-id", "pub-id", "pub-id"),
    ("ext-link", "ext-link", "ext-link"),
    ("pub-id", "ext-link", "pub-id"),
])
def test_adjacent_mixed_citation_identifiers_have_visible_separators(representations):
    identifiers = [("doi", "10.1234/example"), ("pmcid", "PMC654321"), ("pmid", "987654")]
    fields = "".join(
        _synthetic_identifier(kind, value, representation)
        for (kind, value), representation in zip(identifiers, representations, strict=True)
    )
    result = parse(back=(
        '<ref-list><ref id="R1"><mixed-citation>Smith. '
        '<article-title>A synthetic study</article-title>. <source>J Test</source>. '
        '<year>2024</year>;<volume>24</volume>(<issue>1</issue>):<fpage>869</fpage>. '
        + fields + '</mixed-citation></ref></ref-list>'
    ))
    reference = result["references"][0]
    visible = _synthetic_citation_display(reference["text"])
    assert "Smith. A synthetic study. J Test. 2024;24(1):869. " in visible
    for kind, value in identifiers:
        assert reference[kind] == value
        assert visible.count(value) == 1
    for (_, left), (_, right) in zip(identifiers, identifiers[1:]):
        boundary = visible[visible.index(left) + len(left):visible.index(right)]
        assert re.search(r"[\s;,|]", boundary), f"Identifiers run together: {visible}"
    assert reference["source_url"] == "https://doi.org/10.1234/example"


@pytest.mark.parametrize("representation", ["pub-id", "ext-link"])
@pytest.mark.parametrize("separator", [" ", "; ", " ; PMID: "])
def test_mixed_citation_existing_identifier_separators_are_not_rewritten(representation, separator):
    first = _synthetic_identifier("doi", "10.1234/example", representation)
    second = _synthetic_identifier("pmid", "987654", representation)
    result = parse(back=(
        '<ref-list><ref id="R1"><mixed-citation>Existing citation. '
        + first + separator + second + '. End of citation.</mixed-citation></ref></ref-list>'
    ))
    reference = result["references"][0]
    assert _synthetic_citation_display(reference["text"]) == (
        "Existing citation. 10.1234/example" + separator + "987654. End of citation."
    )
    assert reference["doi"] == "10.1234/example"
    assert reference["pmid"] == "987654"


@pytest.mark.parametrize("representation", ["pub-id", "ext-link"])
def test_identifier_spacing_does_not_rewrite_non_citation_prose(representation):
    first = _synthetic_identifier("doi", "10.1234/example", representation)
    second = _synthetic_identifier("pmid", "987654", representation)
    result = parse(body="<p>Literal prefix:" + first + second + ":suffix.</p>")
    visible = _synthetic_citation_display(result["markdown"])
    assert "Literal prefix:10.1234/example987654:suffix." in visible
    assert result["references"] == []


def test_supplement_child_media_preserves_unresolved_href_and_caption_order():
    result = parse(back=(
        '<app-group><app><supplementary-material id="ap01">'
        '<caption><p>Appendices:</p><list list-type="alpha-upper">'
        '<list-item><p>Instructor guide.</p></list-item>'
        '<list-item><p>Learner worksheet.</p></list-item></list></caption>'
        '<media xlink:href="study-s001.zip" mime-subtype="zip"/>'
        '<p><italic>All appendices are provided in the archive.</italic></p>'
        '</supplementary-material></app></app-group>'
    ))
    asset = result["source_assets"][0]
    assert result["source_asset_count"] == 1
    assert asset["source_href"] == "study-s001.zip"
    assert asset["url"] is None
    assert asset["downloaded"] is False
    assert asset["type"] == "media"
    assert asset["provenance"].endswith("app/supplementary-material/media")
    assert not result["source_assets_truncated"]
    assert not result["links"]
    markdown = result["markdown"]
    parts = ["Appendices:", "Instructor guide.", "Learner worksheet.", "study-s001.zip",
             "All appendices are provided in the archive."]
    assert [markdown.index(part) for part in parts] == sorted(markdown.index(part) for part in parts)
    assert markdown.count("Source asset:") == 1
    assert '<a id="ap01"></a>' in markdown


def test_supplement_media_nested_inside_paragraph_is_not_silently_dropped():
    result = parse(body=(
        '<p>Before the supplement.<supplementary-material><p>Nested caption.'
        '<supplementary-material><media xlink:href="appendix.pdf"/>'
        '</supplementary-material></p></supplementary-material>After the supplement.</p>'
    ))
    assert [asset["source_href"] for asset in result["source_assets"]] == ["appendix.pdf"]
    assert result["markdown"].count("Source asset: appendix.pdf") == 1
    assert result["markdown"].index("Before the supplement.") < result["markdown"].index("appendix.pdf")
    assert result["markdown"].index("appendix.pdf") < result["markdown"].index("After the supplement.")


def test_supplement_parent_and_child_addresses_resolve_only_explicit_source_base():
    result = parse(back=(
        '<supplementary-material id="S1" xlink:href="landing.html" '
        'xml:base="https://publisher.example/article/">'
        '<media xlink:href="archive.zip"/></supplementary-material>'
        '<media xlink:href="https://publisher.example/data.csv"/>'
        '<media xlink:href="http://127.0.0.1/private.zip"/>'
    ))
    assets = {asset["source_href"]: asset for asset in result["source_assets"]}
    assert assets["landing.html"]["url"] == "https://publisher.example/article/landing.html"
    assert assets["archive.zip"]["url"] == "https://publisher.example/article/archive.zip"
    assert assets["https://publisher.example/data.csv"]["url"] == "https://publisher.example/data.csv"
    assert assets["http://127.0.0.1/private.zip"]["url"] is None
    assert all(not asset["downloaded"] for asset in assets.values())
    assert all("127.0.0.1" not in target and "/pmc/utils/oa/" not in target for target in result["links"])
    assert all(resource["type"] == "supplement" for resource in result["resources"])


def test_image_only_table_retains_structured_asset_without_claiming_cell_text():
    result = parse(body=(
        '<p>Primary study prose.</p><table-wrap id="t1"><label>Table 1</label>'
        '<caption><p>Observed outcomes.</p></caption><graphic xlink:href="study-t001.webp"/>'
        '</table-wrap>'
    ))
    table = result["tables"][0]
    assert table["xml"] == ""
    assert table["layout_verified"] is False
    assert table["images"][0]["href"] == "study-t001.webp"
    assert table["images"][0]["url"] is None
    image = result["images"][0]
    assert image["source_href"] == "study-t001.webp"
    assert image["src"] is None
    assert image["caption"] == "Observed outcomes."
    assert image["visual_meaning_verified"] is False
    assert image["downloaded"] is False
    assert result["image_count"] == result["source_asset_count"] == 1
    assert result["source_assets"][0]["provenance"].endswith("table-wrap/graphic")
    assert result["source_assets"][0]["source_href"] == "study-t001.webp"
    assert "Table image reference: study-t001.webp" in result["markdown"]
    assert result["links"] == []


def test_table_graphic_alternative_preserves_both_xml_and_asset_reference():
    result = parse(body=(
        '<p>Primary prose.</p><table-wrap id="t2"><label>Table 2</label><alternatives>'
        '<graphic xlink:href="table2.webp"/><table><tbody><tr><td>Reported value</td>'
        '<td>42</td></tr></tbody></table></alternatives></table-wrap>'
    ))
    table = result["tables"][0]
    assert "Reported value" in table["xml"] and "<td>42</td>" in table["xml"]
    assert table["images"][0]["href"] == "table2.webp"
    assert result["images"][0]["source_href"] == "table2.webp"
    assert result["source_assets"][0]["source_href"] == "table2.webp"
    assert "Original table XML" in result["markdown"]
    assert "Table image reference: table2.webp" in result["markdown"]


def test_citation_alternatives_use_one_display_and_retain_identifiers_from_both():
    result = parse(back=(
        '<ref-list><ref id="CR1"><label>1.</label><citation-alternatives>'
        '<element-citation><article-title>A synthetic source</article-title><year>2024</year>'
        '<pub-id pub-id-type="doi">10.1234/alternative</pub-id>'
        '<pub-id pub-id-type="pmid">123456</pub-id>'
        '<ext-link ext-link-type="pmcid" xlink:href="PMC654321"/></element-citation>'
        '<mixed-citation>Researcher. A synthetic source. J Test. 2024;24(1):869. '
        '<pub-id pub-id-type="doi">10.1234/alternative</pub-id>'
        '<pub-id pub-id-type="pmid">123456</pub-id></mixed-citation>'
        '</citation-alternatives></ref></ref-list>'
    ))
    reference = result["references"][0]
    assert reference["text"] == (
        "Researcher. A synthetic source. J Test. 2024;24(1):869. 10.1234/alternative; 123456"
    )
    assert reference["doi"] == "10.1234/alternative"
    assert reference["pmid"] == "123456"
    assert reference["pmcid"] == "PMC654321"
    assert reference["source_links"][0]["identifier"] == "PMC654321"
    assert result["markdown"].count("A synthetic source") == 1


def test_citation_alternatives_with_only_element_citation_keep_field_boundaries():
    result = parse(back=(
        '<ref-list><ref id="CR2"><citation-alternatives><element-citation>'
        '<article-title>Structured-only citation</article-title><year>2024</year>'
        '<pub-id pub-id-type="doi">10.1234/structured</pub-id>'
        '<pub-id pub-id-type="pmid">123456</pub-id>'
        '</element-citation></citation-alternatives></ref></ref-list>'
    ))
    reference = result["references"][0]
    assert reference["text"] == "Structured-only citation. 2024. 10.1234/structured. 123456"
    assert reference["doi"] == "10.1234/structured"
    assert reference["pmid"] == "123456"


def test_plain_citation_doi_does_not_merge_with_appended_typed_pmid():
    result = parse(back=(
        '<ref-list><ref id="CR3"><mixed-citation>Researcher. <italic>J Test</italic>. '
        '2024;24:869. 10.1234/plain<pub-id pub-id-type="pmid">123456</pub-id>'
        '\n<pub-id pub-id-type="doi">10.1234/plain</pub-id>'
        '</mixed-citation></ref></ref-list>'
    ))
    reference = result["references"][0]
    assert reference["text"] == "Researcher. *J Test*. 2024;24:869. 10.1234/plain 123456 10.1234/plain"
    assert reference["doi"] == "10.1234/plain"
    assert reference["pmid"] == "123456"


def _nested_reference(ref_id, text):
    return f'<ref id="{ref_id}"><mixed-citation>{text}</mixed-citation></ref>'


def test_nested_reference_lists_preserve_depth_first_source_order_headings_and_anchors():
    refs = [
        ("CR103", "Root citation before groups."),
        ("CR1", "First group opening citation."),
        ("CR2", "Deeper group citation."),
        ("CR3", "First group closing citation."),
        ("CR104", "Root citation between groups."),
        ("CR4", "Second group citation."),
        ("CR105", "Root citation after groups."),
    ]
    result = parse(back=(
        '<ref-list id="Bib1"><title>Collected references</title>'
        + _nested_reference(*refs[0])
        + '<ref-list id="BSec1"><title>First group</title>'
        + _nested_reference(*refs[1])
        + '<ref-list id="BSec1a"><title>Deeper group</title>'
        + _nested_reference(*refs[2]) + '</ref-list>'
        + _nested_reference(*refs[3]) + '</ref-list>'
        + _nested_reference(*refs[4])
        + '<ref-list id="BSec2"><title>Second group</title>'
        + _nested_reference(*refs[5]) + '</ref-list>'
        + _nested_reference(*refs[6]) + '</ref-list>'
    ))
    assert [ref["id"] for ref in result["references"]] == [ref_id for ref_id, _ in refs]
    assert result["reference_count"] == len(refs)
    markdown = result["markdown"]
    expected_source_order = [
        "Collected references", refs[0][1], "First group", refs[1][1],
        "Deeper group", refs[2][1], refs[3][1], refs[4][1],
        "Second group", refs[5][1], refs[6][1],
    ]
    positions = [markdown.index(value) for value in expected_source_order]
    assert positions == sorted(positions)
    for ref_id, text in refs:
        assert markdown.count(f'<a id="{ref_id}"></a>') == 1
        assert markdown.count(text) == 1
    for group_id, title, level in [
        ("Bib1", "Collected references", 2),
        ("BSec1", "First group", 3),
        ("BSec1a", "Deeper group", 4),
        ("BSec2", "Second group", 3),
    ]:
        assert markdown.count(f'<a id="{group_id}"></a>') == 1
        assert re.search(rf"^{'#' * level} {re.escape(title)}$", markdown, re.MULTILINE)
    assert result["references"][2]["provenance"].endswith("ref-list/ref-list[1]/ref-list/ref")


@pytest.mark.parametrize("separate_work", ["sub-article", "response"])
def test_nested_reference_list_traversal_does_not_collect_separate_work_decoys(separate_work):
    decoy = (
        f'<{separate_work}><body><ref-list id="DecoyBib">'
        + _nested_reference("DecoyRef", "Separate work citation must stay separate.")
        + f'</ref-list></body></{separate_work}>'
    )
    result = parse(
        back=(
            '<ref-list id="Bib1"><ref-list id="BSec1">'
            + _nested_reference("CR1", "Primary work reference.")
            + decoy + '</ref-list></ref-list>'
        ),
        extra=decoy,
    )
    assert [ref["id"] for ref in result["references"]] == ["CR1"]
    assert result["reference_count"] == 1
    assert result["markdown"].count("Primary work reference.") == 1
    assert "DecoyRef" not in result["markdown"]
    assert "Separate work citation" not in result["markdown"]


def test_nested_reference_lists_in_body_are_rendered_but_excluded_from_primary_prose_identity():
    def body_with_citations(title, citation):
        return (
            '<p>Primary prose before references.</p><ref-list id="Bib1">'
            f'<title>{title}</title><ref-list id="BSec1"><title>Nested reference group</title>'
            + _nested_reference("CR1", citation)
            + '</ref-list></ref-list><p>Primary prose after references.</p>'
        )

    first = parse(body=body_with_citations("Original bibliography", "Original cited source."))
    revised = parse(body=body_with_citations("Revised bibliography", "Corrected cited source."))
    for result in (first, revised):
        assert [ref["id"] for ref in result["references"]] == ["CR1"]
        assert result["body_paragraph_count"] == 2
        assert result["full_text"] is True
    assert "Original cited source." in first["markdown"]
    assert "Corrected cited source." in revised["markdown"]
    assert first["references"][0]["text"] != revised["references"][0]["text"]
    expected = "Primary prose before references.\n\nPrimary prose after references."
    assert first["body_text_chars"] == revised["body_text_chars"] == len(expected)
    assert first["body_prose_hash"] == revised["body_prose_hash"] == hashlib.sha256(expected.encode()).hexdigest()
    assert first["body_hash"] == revised["body_hash"]
