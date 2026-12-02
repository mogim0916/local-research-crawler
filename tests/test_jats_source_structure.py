from lxml import html
from markdown_it import MarkdownIt

from local_crawler.jats import extract_jats


def render(body, back=""):
    result = extract_jats(
        f"<article><body>{body}</body><back>{back}</back></article>".encode(),
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
    )
    tree = html.fragment_fromstring(
        MarkdownIt("commonmark", {"html": True}).render(result["markdown"]), create_parent="div"
    )
    return result, tree


def test_statement_in_paragraph_keeps_hypothesis_label_and_target():
    _, tree = render(
        '<p>Before.<statement id="h1" content-type="H1"><p>Hypothesis text.</p></statement>'
        '<statement id="h2" content-type="H2"><label>Author label</label><p>Second text.</p></statement>'
        '<statement id="s" content-type="editorial-note"><p>Third text.</p></statement>After.</p>'
        '<p>See <xref ref-type="statement" rid="h1">H1</xref>.</p>'
    )
    assert tree.xpath('./p[a[@id="h1"]]/following-sibling::p[1]/text()') == ["H1"]
    assert tree.xpath('./p[a[@id="h1"]]/following-sibling::p[2]/text()') == ["Hypothesis text."]
    assert tree.xpath('./p[a[@id="h2"]]/following-sibling::p[1]/text()') == ["Author label"]
    assert tree.xpath('./p[a[@id="s"]]/following-sibling::p[1]/text()') == ["Third text."]
    assert "editorial-note" not in tree.text_content()
    assert tree.xpath('./p/a[@href="#h1"]/text()') == ["H1"]
    assert tree.xpath("./p/text()")[0] == "Before."
    assert "After." in tree.xpath("./p/text()")


def test_table_footnote_literal_plus_and_source_list_render_separately():
    _, tree = render(
        '<table-wrap><label>Table 3</label><table-wrap-foot><fn id="legend">'
        '<p>+ denotes a finding; * denotes significance.</p>'
        '<list list-type="bullet"><list-item><p>Actual item.</p></list-item></list>'
        "</fn></table-wrap-foot></table-wrap>"
    )
    assert tree.xpath('./p[a[@id="legend"]]/following-sibling::*[1][self::p]/text()') == [
        "+ denotes a finding; * denotes significance."
    ]
    assert ["".join(item.itertext()) for item in tree.xpath("./ul/li")] == ["Actual item."]


def test_adjacent_italic_fields_keep_two_emphasis_nodes_and_literal_punctuation():
    _, tree = render(
        "",
        '<ref-list><ref id="r"><mixed-citation>Study. <italic>Journal,</italic>'
        '<italic>35</italic>(3). * retained.</mixed-citation></ref></ref-list>'
    )
    citation = tree.xpath('./p[a[@id="r"]]/following-sibling::p[1]')[0]
    assert citation.xpath("./em/text()") == ["Journal,", "35"]
    assert citation.text_content() == "Study. Journal,35(3). * retained."


def test_punctuation_at_intraword_emphasis_boundaries_and_regular_markdown():
    result, tree = render(
        "<p>appa<bold>-ka</bold> wuli<bold>-nun</bold>; domains<bold>—</bold>especially; "
        "a<italic>x-</italic>b; plain <bold>bold</bold> and <italic>italic</italic>.</p>"
    )
    assert tree.xpath("./p/strong/text()") == ["-ka", "-nun", "—", "bold"]
    assert tree.xpath("./p/em/text()") == ["x-", "italic"]
    assert tree.xpath("./p")[0].text_content() == "appa-ka wuli-nun; domains—especially; ax-b; plain bold and italic."
    assert "plain **bold** and *italic*." in result["markdown"]


def test_typed_id_is_separated_after_literal_doi_and_period():
    result, tree = render(
        "",
        '<ref-list><ref id="r"><mixed-citation>Study. 10.1234/article.'
        '<pub-id pub-id-type="pmid">12345</pub-id> '
        '<pub-id pub-id-type="doi">10.1234/article</pub-id></mixed-citation></ref></ref-list>'
    )
    citation = tree.xpath('./p[a[@id="r"]]/following-sibling::p[1]')[0]
    assert citation.text_content().startswith("Study. 10.1234/article. 12345 10.1234/article ")
    assert result["references"][0]["pmid"] == "12345"
    assert result["references"][0]["doi"] == "10.1234/article"


def test_literal_citation_punctuation_without_a_doi_is_kept():
    _, tree = render(
        "",
        '<ref-list><ref id="r"><mixed-citation>Study.'
        '<pub-id pub-id-type="pmid">12345</pub-id>.</mixed-citation></ref></ref-list>'
    )
    citation = tree.xpath('./p[a[@id="r"]]/following-sibling::p[1]')[0]
    assert citation.text_content().startswith("Study.12345. ")


def test_repeat_table_inline_assets_keep_each_placement_and_raw_xml():
    result, tree = render(
        '<table-wrap id="T1"><graphic href="table.png"/>'
        '<table><tbody><tr><td><inline-graphic id="a" href="cell.png"/></td>'
        '<td><inline-graphic id="b" href="cell.png"/></td></tr></tbody></table></table-wrap>'
    )
    table = result["tables"][0]
    assert [image["href"] for image in table["images"]] == ["table.png", "cell.png", "cell.png"]
    inline = [asset for asset in result["source_assets"] if asset["type"] == "inline-graphic"]
    assert [asset["id"] for asset in inline] == ["a", "b"]
    assert [asset["provenance"].split("/")[-2] for asset in inline] == ["td[1]", "td[2]"]
    assert all(asset["url"] is None and not asset["downloaded"] for asset in inline)
    assert tree.xpath("./pre/code")[0].text_content() == table["xml"] + "\n"
    assert tree.xpath('./p[starts-with(., "Table image reference:")]/text()') == [
        "Table image reference: table.png"
    ]
