"""CommonMark regression tests for source-scoped literal and inline markup."""

from lxml import html
from markdown_it import MarkdownIt

from local_crawler.extraction import extract_html_page


def rendered(markdown):
    parser = MarkdownIt("commonmark", {"html": True})
    return html.fragment_fromstring(parser.render(markdown), create_parent="main")


def test_federal_register_keeps_literal_citation_beside_real_anchor():
    source = rb'''<html><body><div>
      <div class="preamble"><p>Regulatory fixture</p></div>
      <div class="regulatory-text">
        <p>Compare [paragraphs](b)(7)(i) with
          <a href="/d/2025-21621">an actual [section](c) link</a>.</p>
        <pre>code [paragraphs](b)</pre>
        <p>Math remains \(x + 1\).</p>
        <table><tr><td>[paragraphs](b)</td></tr></table>
      </div>
      <div class="end-matter"><p class="frdoc">[FR Doc. 2025-21620 Filed 11-28-25; 8:45 am]</p></div>
    </div></body></html>'''
    url = "https://www.federalregister.gov/documents/full_text/html/2025/12/01/2025-21620.html"
    page = extract_html_page(source, url)
    document = rendered(page["markdown"])
    paragraph, = document.xpath('.//p[starts-with(., "Compare")]')
    assert " ".join(paragraph.text_content().split()) == (
        "Compare [paragraphs](b)(7)(i) with an actual [section](c) link."
    )
    assert paragraph.xpath("./a/@href") == ["https://www.federalregister.gov/d/2025-21621"]
    assert document.xpath('.//pre/code[starts-with(., "code")]/text()') == ["code [paragraphs](b)\n"]
    assert "<td>[paragraphs](b)</td>" in page["markdown"]
    assert r"\(x + 1\)" in page["markdown"]


def test_stanford_no_space_speaker_preserves_authored_text_and_bold():
    raw = b"<p><b>Student:</b>I see.</p><p><b>Student:</b> I see.</p>"
    url = "https://see.stanford.edu/materials/icspacs106b/transcripts/ProgrammingAbstractions-Lecture23.html"
    page = extract_html_page(raw, url)
    paragraphs = rendered(page["markdown"]).xpath(".//p")
    assert [(p.text_content(), p.xpath("./strong/text()")) for p in paragraphs] == [
        ("Student:I see.", ["Student:"]),
        ("Student: I see.", ["Student:"]),
    ]
    assert "**Student:** I see." in page["markdown"]


def test_yale_punctuation_emphasis_preserves_text_and_valid_title_delimiters():
    raw = (b'<div class="layout-content">'
           b'<p>First, Orlando<em>,</em> and then the story.</p>'
           b'<p><em>First title</em>,<em>Second title</em>.</p>'
           b'<blockquote><em>First line<br>Second line<br></em></blockquote>'
           b'</div>')
    page = extract_html_page(raw, "https://oyc.yale.edu/italian-language-and-literature/ital-310/lecture-7")
    document = rendered(page["markdown"])
    paragraphs = document.xpath("./p")
    assert paragraphs[0].text_content() == "First, Orlando, and then the story."
    assert paragraphs[0].xpath("./em/text()") == [","]
    assert paragraphs[1].xpath("./em/text()") == ["First title", "Second title"]
    assert "*First title*,*Second title*" in page["markdown"]
    assert document.xpath(".//blockquote//br")
