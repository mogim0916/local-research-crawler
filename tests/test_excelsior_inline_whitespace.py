from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_sites import _prepare_excelsior_lesson_paragraphs


URL = "https://owl.excelsior.edu/writing-process/supplemental-source-lesson/"
SUFFIX = "A specific follow-up direction applies to this source example."


def example(body):
    return f'<div class="entry themeform"><div class="teal-example"><div class="example">{body}</div></div></div>'


def lesson(body):
    return f'''<html><head><title>Source example</title><meta charset="utf-8"><link rel="canonical" href="{URL}">
    </head><body><main id="content"><div class="hu-pad"><article class="type-page status-publish">
    <h1>Source example</h1>{example(body)}</article></div></main></body></html>'''.encode()


@pytest.mark.parametrize(("inside", "outside", "expected_separator", "following"), [
    ("", "\xa0", "\xa0", ""),
    ("\xa0", "", "\xa0", "<ol><li>First source step.</li></ol>"),
    ("", " ", " ", "<ul><li>First source step.</li></ul>"),
    (" ", "", " ", ""),
])
def test_leading_label_keeps_the_source_separator_with_or_without_a_following_list(
    inside, outside, expected_separator, following,
):
    page = extract_html_page(lesson(f"<strong>CAUTION:{inside}</strong>{outside}{SUFFIX}{following}"), URL)
    rendered = html.fragment_fromstring(MarkdownIt("commonmark").render(page["markdown"]), create_parent=True)
    label, = rendered.xpath('.//p/strong[text()="CAUTION:"]')
    assert label.tail == expected_separator + SUFFIX
    if following:
        assert rendered.xpath('.//li/text()') == ["First source step."]


@pytest.mark.parametrize("body", [
    f"<strong>CAUTION:</strong>{SUFFIX}",
    f"<strong><em>CAUTION:</em></strong>\xa0{SUFFIX}",
    f"<strong>CAUTION:</strong>\xa0{SUFFIX}<br>Keep the structural break.",
    f"<strong>\xa0</strong>\xa0{SUFFIX}",
    f"Before the label <strong>CAUTION:</strong>\xa0{SUFFIX}",
])
def test_genuine_adjacency_nested_marks_and_other_inline_structures_are_not_rewrapped(body):
    source = html.fragment_fromstring(example(body))
    before = html.tostring(source)
    _prepare_excelsior_lesson_paragraphs(source)
    assert html.tostring(source) == before
