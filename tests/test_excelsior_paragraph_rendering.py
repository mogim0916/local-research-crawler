from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page


URL = "https://owl.excelsior.edu/writing-process/novel-evidence-lesson/"
BODY = '''<div class="style-apa-mla-reference">Writer, D. (2025, May 4). <em>New source title</em>.
[Video]. <a href="https://example.org/recording">Recording</a></div>
<div class="teal-example"><div class="example"><strong>CHECK THIS! </strong>The example has two steps.
<ol><li>First step.</li><li>Second step.</li></ol></div></div>
<p>These two examples teach the conventions for quotations and references in writing.</p>
<pre>  sample_code()
    preserve_layout()</pre>'''


def lesson(*, canonical=URL, article="type-page status-publish"):
    return f'''<html><head><title>Source citation lesson</title><link rel="canonical" href="{canonical}">
    </head><body><main id="content"><div class="hu-pad"><article class="{article}">
    <div class="entry themeform"><h1>Source citation lesson</h1>{BODY}</div></article></div></main></body></html>'''.encode()


def rendered(page):
    return html.fragment_fromstring(MarkdownIt("commonmark").render(page["markdown"]), create_parent=True)


def test_authored_citation_and_intro_are_rendered_as_paragraphs_on_a_novel_lesson_route():
    parsed = rendered(extract_html_page(lesson(), URL))
    title, = parsed.xpath('.//em[text()="New source title"]')
    assert " ".join(title.getparent().text_content().split()) == "Writer, D. (2025, May 4). New source title. [Video]. Recording"
    assert title.getparent().xpath('./a/@href') == ["https://example.org/recording"]
    tips, = parsed.xpath('.//strong[text()="CHECK THIS!"]')
    assert tips.getparent().text_content() == "CHECK THIS! The example has two steps."
    assert [node.text_content() for node in parsed.xpath('.//ol/li')] == ["First step.", "Second step."]
    assert parsed.xpath('.//pre/code/text()') == ["  sample_code()\n    preserve_layout()\n"]


@pytest.mark.parametrize(("raw", "url"), [
    (lesson(), URL.replace("owl.excelsior.edu", "owl.excelsior.edu.example")),
    (lesson(canonical=URL + "unrelated/"), URL),
    (lesson(article="type-post status-publish"), URL),
])
def test_same_markup_without_verified_excelsior_lesson_identity_uses_existing_rendering(raw, url):
    page = extract_html_page(raw, url)
    assert "**CHECK THIS!** The example" in page["markdown"]
