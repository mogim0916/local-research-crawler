"""Headings of the source stay headings where the author put them; nothing else becomes one."""

import pytest

from local_crawler import extraction

URL = "https://heading.example.test/document"
FIRST = "The opening paragraph preserves 1.25 rather than 12.5 and records the result without rounding it at all."
SECOND = "The next paragraph explains the output under every tested condition and lists what was left out of it. " * 3


def _page(body, *, title="Observed record", head="", tag="main"):
    raw = (f'<html><head><meta charset="UTF-8"><title>{title}</title>{head}</head>'
           f"<body><{tag}>{body}</{tag}></body></html>").encode()
    return extraction.extract_html_page(raw, URL)


def _markdown(body, **options):
    return _page(body, **options)["markdown"]


def _headings(markdown):
    lines, fenced, found = markdown.splitlines(), False, []
    for line in lines:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and line.startswith("#"):
            found.append(line)
    return found


def test_semantic_headings_keep_their_level_and_inline_markup():
    markdown = _markdown(
        f"<article><header><h1>Article title</h1></header><p>{FIRST}</p><h2>A <strong>precise</strong> title</h2>"
        f'<p>{SECOND}</p><div role="heading" aria-level="3">실험 3 결과</div><p>{FIRST}</p></article>')
    assert _headings(markdown) == ["# Article title", "## A **precise** title", "### 실험 3 결과"]


@pytest.mark.parametrize("candidate", [
    "<nav><h2>Navigation label</h2></nav>",
    "<footer><h2>Navigation label</h2></footer>",
    "<aside><h2>Navigation label</h2></aside>",
    '<div role="navigation"><h2>Navigation label</h2></div>',
    '<div role="banner"><h2>Navigation label</h2></div>',
    '<div role="dialog"><h2>Navigation label</h2></div>',
    '<div class="related-posts"><h2>Navigation label</h2></div>',
    '<div class="sidebar"><h2>Navigation label</h2></div>',
    "<div hidden><h2>Navigation label</h2></div>",
    '<div aria-hidden=" true "><h2>Navigation label</h2></div>',
    '<div style="visibility: hidden"><h2>Navigation label</h2></div>',
    '<div class="paywall"><h2>Navigation label</h2></div>',
    '<h2 class="visually-hidden">Navigation label</h2>',
    "<pre><h2>Navigation label</h2></pre>",
    '<div role="heading" aria-level="12">Navigation label</div>',
    '<div role="heading">Navigation label</div>',
    "<p><strong>Navigation label</strong></p>",
])
def test_menus_side_boxes_hidden_parts_and_bold_prose_never_become_headings(candidate):
    markdown = _markdown(f"<h1>Observed record</h1><p>{FIRST}</p>{candidate}<p>{SECOND}</p>")
    assert not any("Navigation label" in line for line in _headings(markdown))
    assert "1.25 rather than 12.5" in markdown


def test_a_hidden_part_of_a_heading_is_never_shown():
    markdown = _markdown(f"<h1>Observed record</h1><h2>Visible <span hidden>secret</span></h2><p>{FIRST}</p>"
                         f"<p>{SECOND}</p>")
    assert "## Visible" in markdown and "secret" not in markdown


def test_the_site_name_is_not_added_as_a_headline_and_matching_prose_stays_prose():
    markdown = _markdown(
        f"<article><p>Key observations began with sampling. {FIRST}</p><p>{SECOND}</p></article>",
        title="Publisher", head='<meta property="og:site_name" content="Publisher">', tag="div")
    assert not _headings(markdown)
    assert "Key observations began with sampling." in markdown


def test_repeated_headings_stay_apart_from_prose_that_says_the_same():
    markdown = _markdown(f"<h1>Observed record</h1><h2>Repeated   heading</h2><p>{FIRST}</p>"
                         f"<h2>Repeated heading</h2><p>Repeated heading</p><p>{SECOND}</p>")
    assert _headings(markdown) == ["# Observed record", "## Repeated heading", "## Repeated heading"]
    assert markdown.count("Repeated heading") == 3


def test_text_inside_code_is_neither_promoted_nor_changed():
    fence = "## Observations\n\nObservations\nA following paragraph."
    markdown = _markdown(f"<h1>Observed record</h1><p>{FIRST}</p><pre><code>{fence}</code></pre>"
                         f"<h2>Observations</h2><p>{SECOND}</p>")
    assert fence in markdown
    assert _headings(markdown) == ["# Observed record", "## Observations"]


def test_a_heading_stands_before_its_own_paragraph_among_repeated_ones():
    pairs = "<p>Note</p><p>Different paragraph of the record with enough words to be kept.</p>" * 40
    markdown = _markdown(f"{pairs}<h2>Missing title</h2><p>Note</p><p>{FIRST}</p>{pairs}")
    assert markdown.count("## Missing title") == 1
    assert f"## Missing title\n\nNote\n\n{FIRST}" in markdown


def test_two_headings_with_the_same_words_keep_their_own_levels():
    markdown = _markdown(f"<h1>Observed record</h1><p>{FIRST}</p><h2>A **title**</h2><hr>"
                         f"<h3>A <strong>title</strong></h3><p>{SECOND}</p>")
    assert [line.split()[0] for line in _headings(markdown)] == ["#", "##", "###"]


def test_an_article_header_heading_survives_deep_wrappers():
    start, end = "<div>" * 150, "</div>" * 150
    markdown = _markdown(
        f"{start}<article><header><h2>Visible <span><em>title</em></span></h2></header><p>{FIRST}</p>"
        f"<h3>Hidden <span hidden><em>phrase</em></span></h3><p>{SECOND}</p></article>{end}")
    assert "## Visible *title*" in markdown and "phrase" not in markdown


@pytest.mark.parametrize("title, front_matter", [("Nullable fields (language reference)", True),
                                                 ("폴더별 저장 방식", False)])
def test_a_title_in_its_own_box_before_the_body_is_the_first_heading(title, front_matter):
    preface = "<div><p>Note</p><p>Preliminary material precedes the article.</p></div>" if front_matter else ""
    note = '<div><p>Note</p><p>Use the <a href="/reference">source link</a>.</p></div>' if front_matter else ""
    page = _page(f'{preface}<div class="content"><h1>{title}</h1></div><div class="content">{note}'
                 f"<p>{FIRST}</p><h2>Measurements</h2><p>{SECOND}</p></div>", title=title)
    markdown = page["markdown"]
    assert page["engine"] == "markdownify:generic"
    assert markdown.count(f"# {title}") == 1
    assert markdown.index(f"# {title}") < markdown.index(FIRST) < markdown.index("## Measurements")
