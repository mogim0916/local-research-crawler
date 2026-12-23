from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page


HOST = "https://www.uvu.edu"
URL = HOST + "/writingcenter/handouts/mla-format.html"
SOURCE = "/writingcenter/images/handouts/nasalogo.png"
CAPTIONS = ("Fig. 2 Example with a full citation.", "Fig. 2 Example with a partial citation.")


def figure(src=SOURCE, caption=CAPTIONS[0], alt="NASA insignia logo"):
    return f'''<p class="text-center"><img src="{src}" alt="{alt}" title="Original image title"></p>
    <p>{caption}</p>'''


def handout(*, figures=None, main_id="content-wrap"):
    if figures is None:
        figures = figure() + figure(caption=CAPTIONS[1])
    instructions = "These instructional paragraphs give students the context needed for citation practice. "
    prose = "".join(f"<p>Paragraph {number}. {instructions * 2}</p>" for number in range(8))
    return f'''<html><head><title>Citation lesson</title></head><body>
    <header><img alt="University logo" src="/_common/images/uvu-mono.svg"></header>
    <main id="{main_id}"><div class="region"><h1>Citing Images</h1>{prose}{figures}
    {figure('/_common/images/wolverine-logo.svg', 'Figure 9. Athletics emblem.', 'UVU Athletics logo')}
    </div></main><footer><img alt="University logo" src="/_common/images/uvu-mono.svg"></footer></body></html>'''.encode()


def test_citation_logo_image_preserves_two_body_placements_and_one_inventory_url():
    page = extract_html_page(handout(), URL)
    assert page["images"] == [{"src": HOST + SOURCE, "alt": "NASA insignia logo", "caption": CAPTIONS[0]}]
    assert page["image_count"] == 1 and page["engine"] == "markdownify:generic"
    rendered = html.fragment_fromstring(MarkdownIt("commonmark").render(page["markdown"]), create_parent=True)
    images = rendered.xpath(".//img")
    assert [image.get("src") for image in images] == [HOST + SOURCE] * 2
    assert [image.get("alt") for image in images] == ["NASA insignia logo"] * 2
    assert [image.getparent().getnext().text_content() for image in images] == list(CAPTIONS)


@pytest.mark.parametrize(("raw", "url"), [
    (handout(), URL.replace("www.uvu.edu", "www.uvu.edu.example")),
    (handout(), URL.replace("mla-format", "prewriting-and-outlining")),
    (handout(main_id="other"), URL),
    (handout(figures=figure(caption="Administrative branding ornament")), URL),
])
def test_nonlesson_logo_or_nonverified_placement_preserves_existing_logo_exclusions(raw, url):
    page = extract_html_page(raw, url)
    assert page["images"] == [] and page["image_count"] == 0
    assert "nasalogo.png" not in page["markdown"] and "/_common/images/" not in page["markdown"]
