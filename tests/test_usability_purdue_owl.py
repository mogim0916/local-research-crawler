from pathlib import Path

from lxml import html
import pytest

from local_crawler.extraction import extract_html_page


URL = ("https://owl.purdue.edu/owl/graduate_writing/thesis_and_dissertation/"
       "genre_analysis_reverse_outline.html")
RAW = (Path(__file__).parent / "fixtures" / "purdue_owl_revision_synthetic.html").read_bytes()


def test_purdue_owl_static_lesson_preserves_explanation_and_resources():
    result = extract_html_page(RAW, URL)
    markdown = result["markdown"]
    assert result["quality"]["adapter"] == "purdue-owl-lesson"
    assert result["engine"] == "markdownify:purdue-owl-lesson"
    assert result["title"] == "Genre Analysis & Reverse Outlining"
    assert markdown.startswith("# Genre Analysis & Reverse Outlining")
    assert "Genre analysis compares model documents" in markdown
    assert "Reverse outlining labels what each paragraph says and does." in markdown
    assert "statements.This example stays literal." in markdown
    assert "Compare a whole document with its smaller sections." in markdown
    assert "checking the argument." in markdown
    assert "decoy" not in markdown
    assert "[Genre practice (PDF)](https://owl.purdue.edu/owl/graduate_writing/documents/synthetic-genre.pdf)" in markdown
    assert "https://owl.purdue.edu/owl/general_writing/the_writing_process/synthetic-reverse.html" in markdown
    assert {item["type"] for item in result["resources"]} == {"pdf", "transcript", "video"}
    assert len(result["resources"]) == 3
    assert all("decoy" not in item["label"].lower() for item in result["resources"])
    assert result["quality"]["source_reviewed"] is False


def test_purdue_owl_same_template_supports_another_lesson_and_visible_title():
    raw = RAW.replace(b'<h1 id="main-heading">Genre Analysis &amp; Reverse Outlining</h1>',
                      b'<h1 id="main-heading">Synthetic Paragraph Workshop</h1>')
    # The old HTML title deliberately remains, so the observed lesson h1 must win.
    result = extract_html_page(raw, "https://owl.purdue.edu/owl/general_writing/synthetic_workshop.html")
    assert result["quality"]["adapter"] == "purdue-owl-lesson"
    assert result["title"] == "Synthetic Paragraph Workshop"
    assert result["markdown"].startswith("# Synthetic Paragraph Workshop")
    assert "Genre analysis compares model documents" in result["markdown"]
    assert "decoy" not in result["markdown"]


@pytest.mark.parametrize("url", [
    URL.replace("owl.purdue.edu", "example.org"),
    URL.replace("owl.purdue.edu", "owl.purdue.edu.example.org"),
    URL.replace("/owl/graduate_writing/", "/writinglab/graduate_writing/"),
    "https://owl.purdue.edu/",
    "https://owl.purdue.edu/index.html",
    "https://owl.purdue.edu/owl/",
    "https://owl.purdue.edu/owl/index.html",
    URL.replace("genre_analysis_reverse_outline.html", "index.html"),
    URL.removesuffix(".html"),
    URL.replace(".html", ".pdf"),
])
def test_purdue_owl_adapter_does_not_apply_to_other_urls(url):
    result = extract_html_page(RAW, url)
    assert result["quality"]["adapter"] == "generic"
    assert result["engine"] == "markdownify:generic"


@pytest.mark.parametrize("original,replacement", [
    (b'id="content__main"', b'id="other-content"'),
    (b'class="content__group printarea"', b'class="other-region"'),
    (b'id="main-heading"', b'id="other-heading"'),
    (b'<h1 id="main-heading">Genre Analysis &amp; Reverse Outlining</h1>',
     b'<h1 id="main-heading"> </h1>'),
    (b'<h1 id="main-heading">', b'<h1 id="main-heading">Duplicate title</h1><h1 id="main-heading">'),
    (b'<article id="content__main" class="content__main" role="main">',
     b'<article id="content__main" class="content__main" role="main"></article>'
     b'<article id="content__main" class="content__main" role="main">'),
    (b'</section>\n</article>', b'</section><section class="content__group printarea"><p>Ambiguous second lesson.</p></section>\n</article>'),
])
def test_purdue_owl_adapter_requires_observed_unique_lesson_structure(original, replacement):
    assert original in RAW
    result = extract_html_page(RAW.replace(original, replacement), URL)
    assert result["quality"]["adapter"] == "generic"


@pytest.mark.parametrize("paragraph", [None, "", " \n ", '<iframe src="https://www.youtube.com/embed/empty"></iframe>'])
def test_purdue_owl_empty_lesson_remains_generic(paragraph):
    root = html.fromstring(RAW)
    lesson = root.xpath('//section[@class="content__group printarea"]')[0]
    for child in list(lesson):
        lesson.remove(child)
    if paragraph is not None:
        lesson.append(html.fragment_fromstring("<p>" + paragraph + "</p>"))
    result = extract_html_page(html.tostring(root), URL)
    assert result["quality"]["adapter"] == "generic"
