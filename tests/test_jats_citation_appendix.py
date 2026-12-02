"""Scoped JATS rendering checks for the draft patch."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from lxml import etree, html
from markdown_it import MarkdownIt
import pytest

from local_crawler.jats import extract_jats
from local_crawler.pmc_fulltext import extract_pmc_efetch


WORKSPACE = next(parent for parent in Path(__file__).resolve().parents if (parent / "pyproject.toml").is_file())
DATA = WORKSPACE / "data" / "research-expansion"
RUN = "20261130T122647Z"
URL = "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"


def render(body, back=""):
    return extract_jats(f"<article><body>{body}</body><back>{back}</back></article>".encode(), URL)


def inline_range(markdown):
    match = re.search(r"\(<a href=\"#r1\">1</a>.*?<a href=\"#r7\">7</a>\)", markdown)
    assert match
    return html.fragment_fromstring(match[0], create_parent="span")


def test_reference_range_preserves_source_text_and_all_local_destinations():
    result = render(
        '<p>Read the evidence (<xref ref-type="bibr" rid="r1">1</xref>'
        '<xref ref-type="bibr" rid="r2 r3"/>'
        '<xref ref-type="bibr" rid="r4"> </xref>'
        '<xref ref-type="bibr" rid="r5"/>'
        '<xref ref-type="bibr" rid="r6"/>–<xref ref-type="bibr" rid="r7">7</xref>).'
        ' <xref ref-type="bibr"/>Follow-up.</p>',
        "<ref-list>" + "".join(f'<ref id="r{i}"><label>{i}</label><mixed-citation>Ref {i}.</mixed-citation></ref>'
                               for i in range(1, 8)) + "</ref-list>",
    )
    markdown = result["markdown"]
    citation = inline_range(markdown)
    assert citation.text_content() == "(1–7)"
    assert citation.xpath("./a/@href") == [f"#r{i}" for i in range(1, 8)]
    assert all(f'<a id="r{i}"></a>' in markdown for i in range(1, 8))
    assert "). Follow-up." in markdown
    # The independent source-prose identity still counts the literal XML space.
    assert result["body_text_chars"] == len("Read the evidence (1 –7). Follow-up.")


def test_non_bibliography_target_behavior_and_existing_labels_are_unchanged():
    markdown = render(
        '<p>See <xref ref-type="fig" rid="F1"/> or '
        '<xref ref-type="table" rid="T1"/>. '
        '<xref rid="U1"/>; <xref ref-type="bibr" rid="R1">Author &amp; team</xref>; '
        '<xref ref-type="bibr">in press</xref>.</p>',
    )["markdown"]
    assert '<a href="#F1">F1</a>' in markdown
    assert '<a href="#T1">T1</a>' in markdown
    assert '<a href="#U1">U1</a>' in markdown
    assert '<a href="#R1">Author &amp; team</a>; in press.' in markdown


def test_empty_bibliography_anchor_escapes_target_and_keeps_source_punctuation():
    markdown = render(
        '<p>Before<xref ref-type="bibr" rid="x&quot;&gt;&lt;tag"/>after.</p>',
    )["markdown"]
    assert 'Before<a href="#x&quot;&gt;&lt;tag"></a>after.' in markdown
    assert "<tag" not in markdown


def test_appendix_target_precedes_title_and_leaves_body_and_cells_unchanged():
    body = '<p>See <xref ref-type="app" rid="a1">Appendix A</xref>.</p>'
    back = (
        '<app-group id="group"><app id="a1"><title>Supplemental analysis</title>'
        '<p>Text remains in the appendix.</p><table-wrap id="t1"><label>Table A</label>'
        "<table><tbody><tr><td colspan=\"2\">A retained cell</td></tr></tbody></table>"
        "</table-wrap></app><app><title>Unidentified appendix</title></app></app-group>"
    )
    result = render(body, back)
    markdown = result["markdown"]
    assert '<a href="#a1">Appendix A</a>' in markdown
    assert markdown.count('<a id="a1"></a>') == 1
    assert '<a id="a1"></a>\n\n## Supplemental analysis' in markdown
    assert '<a id="group"></a>' not in markdown
    assert "Text remains in the appendix." in markdown
    assert '<td colspan="2">A retained cell</td>' in result["tables"][0]["xml"]
    assert result["body_hash"] == render(body)["body_hash"]
    assert result["body_paragraph_count"] == 1
    assert result["body_text_chars"] == len("See Appendix A.")


def saved(capture):
    raw_path = DATA / "raw" / f"{capture}.xml"
    page_path = DATA / "pages" / RUN / f"{capture}.json"
    if not (raw_path.is_file() and page_path.is_file()):
        pytest.skip("Saved expansion capture is not installed.")
    raw = raw_path.read_bytes()
    page = json.loads(page_path.read_text(encoding="utf-8"))
    return raw, page


def test_actual_empty_bibliography_targets_and_ordered_item_continuations():
    raw, old = saved("exp-c4260075370d8e43b7a8")
    assert hashlib.sha256(raw).hexdigest() == "05d20075a05dceec136523080bdec7663bf60bb8bcfb968d5c70734ea1d23c16"
    root = etree.fromstring(raw, etree.XMLParser(load_dtd=False, resolve_entities=False, no_network=True))
    targets = Counter(xref.get("rid") for xref in root.xpath('//xref[@ref-type="bibr" and not(normalize-space(.))]'))
    assert sum(targets.values()) == 16
    result = extract_pmc_efetch(raw, old["final_url"])
    markdown = result["markdown"]
    expected = old["markdown"]
    for rid, count in targets.items():
        synthetic = f'<a href="#{rid}">{rid}</a>'
        anchor = f'<a href="#{rid}"></a>'
        assert expected.count(synthetic) == markdown.count(anchor) == count
        assert f'<a id="{rid}"></a>' in markdown
        expected = expected.replace(synthetic, anchor)
    # The saved baseline used two spaces before continuation lines in
    # ordered items 3 and 6. The source keeps both MathML fences in each item.
    continuations = (
        (3, "Statistics are likely to be released", "4. In our mechanisms", ["i210", "i211"]),
        (6, "The statistics used in these studies", "7. We assume", ["i212", "i213"]),
    )
    source_list, = root.xpath("./article/body/sec[7]/sec[6]/p[3]/list[@list-type='order']")
    rendered = html.fragment_fromstring(MarkdownIt("commonmark", {"html": True}).render(markdown),
                                        create_parent="div")
    expected_lines = expected.split("\n")
    for ordinal, prefix, next_item, math_ids in continuations:
        assert source_list.xpath(f'./list-item[{ordinal}]//*[local-name()="math"]/@id') == math_ids
        start, = [i for i, line in enumerate(expected_lines) if line.startswith(f"{ordinal}. {prefix}")]
        end, = [i for i, line in enumerate(expected_lines) if line.startswith(next_item)]
        continuation = expected_lines[start + 1:end]
        assert len(continuation) == 12 and all(line.startswith("  ") for line in continuation)
        expected_lines[start + 1:end] = [" " + line for line in continuation]

        rendered_item, = rendered.xpath(".//ol/li[starts-with(normalize-space(.), $prefix)]", prefix=prefix)
        assert len(rendered_item.xpath("./preceding-sibling::li")) == ordinal - 1
        code_blocks = rendered_item.xpath("./pre/code/text()")
        assert len(code_blocks) == len(math_ids)
        assert all(f'id="{math_id}"' in code for math_id, code in zip(math_ids, code_blocks))
    # Five source definitions now retain their explicit destinations. Four
    # place a new paragraph directly after the displayed MathML.
    statements = root.xpath("./article/body//statement")
    assert [node.get("id") for node in statements] == [f"st{i}" for i in range(1, 6)]
    boundaries = (None, ("me3", "where"), ("me4", "where the"), ("me5", "where"), ("me6", "where the"))
    for ordinal, (statement, boundary) in enumerate(zip(statements, boundaries), 1):
        heading = f"Definition {ordinal}"
        assert statement.findtext("label") == heading
        anchor = f'<a id="{statement.get("id")}"></a>'
        start, = [i for i, line in enumerate(expected_lines) if line == heading]
        expected_lines[start:start] = [anchor, ""]
        assert markdown.count(anchor) == 1
        if boundary:
            math_id, connector = boundary
            first, following = statement.findall("p")
            assert first.xpath('./disp-formula//*[local-name()="math"]/@id') == [math_id]
            assert (following.text or "").strip() == connector
            formula, = [i for i, line in enumerate(expected_lines) if f'id="{math_id}"' in line]
            assert expected_lines[formula + 1:formula + 6] == [
                "```", "", "", "", f"{connector} [MathML source — rendering and meaning unverified]",
            ]
            del expected_lines[formula + 3:formula + 5]
    assert markdown == "\n".join(expected_lines)
    assert inline_range(markdown).text_content() == "(1–7)"


@pytest.mark.parametrize(("capture", "app_id", "paragraphs", "cells"), [
    ("exp-1a75a833fea223cd095b", "app1-kjme-24-1-39-7", 1, 240),
    ("exp-1dd15c0b59e75adde679", "app1-jkbns-26-017", 11, 0),
])
def test_actual_korean_appends_preserve_every_body_and_cell_with_source_target(capture, app_id, paragraphs, cells):
    raw, old = saved(capture)
    root = etree.fromstring(raw, etree.XMLParser(load_dtd=False, resolve_entities=False, no_network=True))
    app = root.xpath("//back/app-group/app[@id=$identifier]", identifier=app_id)
    assert len(app) == 1
    assert len(app[0].xpath(".//p")) == paragraphs
    assert len(app[0].xpath(".//td|.//th")) == cells
    result = extract_pmc_efetch(raw, old["final_url"])
    markdown = result["markdown"]
    anchor = f'<a id="{app_id}"></a>\n\n'
    assert f'<a href="#{app_id}">Appendix 1</a>' in markdown
    assert markdown.count(anchor) == 1
    assert markdown.replace(anchor, "", 1) == old["markdown"]
    app_title = " ".join("".join(app[0].find("title").itertext()).split())
    assert markdown.split(anchor, 1)[1].startswith(f"Appendix 1.\n\n## {app_title}\n")
