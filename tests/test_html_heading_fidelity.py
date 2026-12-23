from hashlib import sha256

from lxml import html
import pytest

from local_crawler import extraction
from local_crawler.devdocs import _sha


def edit(source, markdown):
    root = html.document_fromstring(source)
    content = root.xpath("//article|//main|//body")[-1]
    for start, end, replacement in reversed(extraction._dom_heading_edits(root, content, markdown)):
        markdown = markdown[:start] + replacement + markdown[end:]
    return markdown


def test_standalone_semantic_headings_keep_existing_inline_markdown():
    source = """
    <article>
      <header><h1>Article title</h1></header>
      <p>First authored paragraph.</p>
      <h2>A <strong>precise</strong> title</h2>
      <p>Second authored paragraph.</p>
      <div role="heading" aria-level="3">실험 3 결과</div>
      <p>Third authored paragraph.</p>
    </article>
    """
    markdown = ("Article title\n\nFirst authored paragraph.\n\nA **precise** title\n\n"
                "Second authored paragraph.\n\n## 실험 3 결과\n\nThird authored paragraph.")
    assert edit(source, markdown) == (
        "# Article title\n\nFirst authored paragraph.\n\n## A **precise** title\n\n"
        "Second authored paragraph.\n\n### 실험 3 결과\n\nThird authored paragraph."
    )


@pytest.mark.parametrize("candidate", [
    '<nav><h1>Navigation label</h1></nav>',
    '<header><h1>Navigation label</h1></header>',
    '<footer><h1>Navigation label</h1></footer>',
    '<aside><h1>Navigation label</h1></aside>',
    '<div role="banner"><h1>Navigation label</h1></div>',
    '<div role="dialog"><h1>Navigation label</h1></div>',
    '<div hidden><h1>Navigation label</h1></div>',
    '<div aria-hidden=" true "><h1>Navigation label</h1></div>',
    '<div style="visibility: hidden"><h1>Navigation label</h1></div>',
    '<pre><h1>Navigation label</h1></pre>',
    '<table><tr><td><h1>Navigation label</h1></td></tr></table>',
    '<div role="heading" aria-level="12">Navigation label</div>',
    '<div role="heading">Navigation label</div>',
    '<p><strong>Navigation label</strong></p>',
    '<h1><p>Navigation label</p></h1>',
    '<h1>Navigation <span hidden>label</span></h1>',
    '<a href="/related"><h1>Navigation label</h1></a>',
])
def test_uncertain_or_nonbody_headings_are_left_alone(candidate):
    source = f"<main>{candidate}<p>First paragraph.</p><p>Second paragraph.</p></main>"
    rest = "First paragraph.\n\nSecond paragraph."
    assert edit(source, rest) == rest
    assert edit(source, "Navigation label\n\n" + rest) == "Navigation label\n\n" + rest


def test_site_name_and_matching_prose_are_not_promoted():
    source = """<html><head><meta property="og:site_name" content="Publisher"></head>
    <body><article><h1>Publisher</h1><p>First paragraph.</p>
    <h2>Key observations</h2><p>Key observations began with sampling.</p>
    <p>Second paragraph.</p></article></body></html>"""
    markdown = "Publisher\n\nFirst paragraph.\n\nKey observations began with sampling.\n\nSecond paragraph."
    assert edit(source, markdown) == markdown
    source = ("<main><h1>Key observations</h1><p><strong>Key observations</strong></p>"
              "<p>Second paragraph.</p></main>")
    markdown = "**Key observations**\n\nSecond paragraph."
    assert edit(source, markdown) == markdown


def test_existing_line_inside_a_fence_or_multiline_prose_is_not_a_heading():
    source = "<main><h2>Observations</h2><p>A following paragraph.</p></main>"
    for markdown in (
        "~~~\n\nObservations\n\nA following paragraph.\n\n~~~",
        "A previous sentence.\nObservations\n\nA following paragraph.",
        "<table>\n\nObservations\n\nA following paragraph.\n\n</table>",
    ):
        assert edit(source, markdown) == markdown


def test_retained_plain_headings_can_skip_paragraph_index_with_ordered_duplicates(monkeypatch):
    source = ('<main><h2>Repeated   heading</h2><p>Ordinary paragraph.</p>'
              '<h2>Repeated heading</h2><p>Repeated heading</p>'
              '<div role="heading" aria-level="3">결과</div></main>')
    markdown = ("## Repeated\theading\n \t\nOrdinary paragraph."
                "\n\n## Repeated heading\n\nRepeated heading\n\n### 결과")

    def unexpected_index(_markdown):
        pytest.fail("Retained plain headings require no paragraph index")

    monkeypatch.setattr(extraction, "_heading_markdown_blocks", unexpected_index)
    assert edit(source, markdown) == markdown


@pytest.mark.parametrize("source, markdown", [
    ("<h2>A</h2><h3>B</h3>", "### B\n\n## A"),
    ("<h2>A</h2><h2>A</h2>", "## A"),
    ("<h2>A</h2>", "## A\n\n## A"),
    ("<h2>A</h2>", "### A"),
    ("<h2>A</h2>", "## A ##"),
    ("<h2>A</h2>", "Leading prose\n## A"),
    ("<h2>A</h2>", "## A\nContinuing prose"),
    ("<h2>A</h2>", "   ```\n\n## A\n\n```"),
    ("<h2>A</h2>", "~~~~ text\n\n## A\n\n~~~"),
    ("<h2>A</h2>", "$$\n\n## A\n\n$$"),
    ("<h2>A</h2>", "\\[\n\n## A\n\n\\]"),
    ("<h2>A</h2>", "<table>\n\n## A\n\n</table>"),
    ("<h2>A</h2>", "|A|\n|---|\n\n## A"),
    ("<h2><a href='/a'>A</a></h2>", "## [A](/a)"),
    ("<h2><em>A</em></h2>", "## *A*"),
])
def test_uncertain_headings_use_paragraph_index(monkeypatch, source, markdown):
    calls = []
    index = extraction._heading_markdown_blocks

    def observe(value):
        calls.append(value)
        return index(value)

    monkeypatch.setattr(extraction, "_heading_markdown_blocks", observe)
    assert edit(f"<main>{source}</main>", markdown) == markdown
    assert calls == [markdown]


def test_fenced_decoy_does_not_prevent_repair_of_the_real_heading():
    source = "<main><h2>Observations</h2><p>A following paragraph.</p></main>"
    fence = "~~~~ markdown\n\n## Observations\n\n~~~\n\n~~~~"
    markdown = fence + "\n\n### Observations\n\nA following paragraph."
    assert edit(source, markdown) == fence + "\n\n## Observations\n\nA following paragraph."


def test_duplicate_neighbor_runs_do_not_place_an_omitted_h1():
    source = "<main><h1>Missing title</h1><p>Note</p><p>Opening paragraph.</p></main>"
    markdown = "Note\n\nOpening paragraph.\n\nNote\n\nOpening paragraph."
    assert edit(source, markdown) == markdown
    markdown = "Front matter.\n\nNote\n\nUnrelated paragraph.\n\nNote\n\nOpening paragraph."
    assert edit(source, markdown) == markdown.replace(
        "\n\nNote\n\nOpening", "\n\n# Missing title\n\nNote\n\nOpening"
    )


def test_repeated_anchor_index_retains_the_only_consecutive_pair():
    source = "<main><h1>Missing title</h1><p>Note</p><p>Opening paragraph.</p></main>"
    repeated_before = "Note\n\nDifferent paragraph.\n\n" * 400
    repeated_after = "\n\nDifferent paragraph.\n\nOpening paragraph." * 400
    markdown = repeated_before + "Note\n\nOpening paragraph." + repeated_after
    assert edit(source, markdown) == (
        repeated_before + "# Missing title\n\nNote\n\nOpening paragraph." + repeated_after
    )


def test_overlapping_marker_edits_keep_their_existing_order():
    # The plain and rendered spellings of two authored headings identify the
    # same line. Source neighbors on opposite sides permit both edits.
    source = ("<main><p>Previous paragraph.</p><h2>A **title**</h2><hr>"
              "<h3>A <strong>title</strong></h3><p>Next paragraph.</p></main>")
    markdown = "Previous paragraph.\n\n# A **title**\n\nNext paragraph."
    assert edit(source, markdown) == "Previous paragraph.\n\n#### A **title**\n\nNext paragraph."


def test_role_heading_paragraph_uses_marked_hits_and_nonoverlapping_source_counts():
    # The body starts 'ababa', containing one non-overlapping 'aba'.
    source = '<main><p role="heading" aria-level="3">aba</p><p>ba follows.</p></main>'
    markdown = "## aba\n\nba follows."
    assert edit(source, markdown) == "### aba\n\nba follows."


def test_deep_wrapper_scope_distinguishes_article_header_and_hidden_inline_content():
    wrapper_start, wrapper_end = "<div>" * 180, "</div>" * 180
    source = (f"<main>{wrapper_start}<header><h1>Outside article</h1></header>"
              "<article><header><h2>Visible <span><em>title</em></span></h2></header>"
              "<p>Next paragraph.</p><h3>Hidden <span aria-hidden='true'><em>phrase</em></span></h3>"
              f"<p>Last paragraph.</p></article>{wrapper_end}</main>")
    markdown = ("Outside article\n\nVisible *title*\n\nNext paragraph.\n\n"
                "Hidden *phrase*\n\nLast paragraph.")
    assert edit(source, markdown) == markdown.replace("Visible *title*", "## Visible *title*")


@pytest.mark.parametrize("title, front_matter", [
    ("Nullable fields (language reference)", True),
    ("폴더별 저장 방식", False),
])
def test_generic_renderer_recovers_title_only_div_before_the_authored_body(monkeypatch, title, front_matter):
    preface = '<div><p>Note</p><p>Preliminary material precedes the article.</p></div>' if front_matter else ""
    note = '<div><p>Note</p><p>Use the <a href="/reference">source link</a>.</p></div>' if front_matter else ""
    intro = "The opening paragraph preserves 1.25 rather than 12.5 and records the result without rounding."
    continuation = "The next paragraph explains the output under all tested conditions. " * 6
    raw = (f'<html><head><meta charset="UTF-8"></head><body><main>{preface}'
           f'<div class="content"><h1>{title}</h1></div><div class="content">{note}'
           f'<p>{intro}</p><h2>Measurements</h2><p>{continuation}</p>'
           '</div></main></body></html>').encode()
    url = "https://heading.example.test/document"
    with monkeypatch.context() as baseline:
        baseline.setattr(extraction, "_dom_heading_edits", lambda *args: [])
        before = extraction.extract_html_page(raw, url)
    after = extraction.extract_html_page(raw, url)
    assert before["engine"] == after["engine"] == "markdownify:generic"
    old = before.pop("markdown")
    new = after.pop("markdown")
    assert title not in old
    anchor = "Note\n\nUse the [source link]" if front_matter else intro
    at = old.index(anchor)
    inserted = f"# {title}\n\n"
    assert new == old[:at] + inserted + old[at:]
    assert new.encode().replace(inserted.encode(), b"", 1) == old.encode()
    assert before == after
    assert _sha(new) == sha256(new.encode()).hexdigest() != _sha(old)
