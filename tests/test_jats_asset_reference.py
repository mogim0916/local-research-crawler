"""Regression tests for JATS image-only formulas in the isolated draft."""

from hashlib import sha256
import json
from pathlib import Path
import re

from lxml import etree
import pytest

from local_crawler.jats import extract_jats
from local_crawler.pmc_fulltext import extract_pmc_efetch


WORKSPACE = next(parent for parent in Path(__file__).resolve().parents if (parent / "pyproject.toml").is_file())
DATA = WORKSPACE / "data" / "research-expansion"
RUN = "20261130T122647Z"
XLINK = "{http://www.w3.org/1999/xlink}href"


def render(body):
    return extract_jats(
        ('<article xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:mml="http://www.w3.org/1998/Math/MathML">'
         f"<body>{body}</body></article>").encode(),
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
    )


def test_formula_keeps_publisher_label_alt_caption_and_asset_locators_separate():
    output = render(
        '<p>Narrative before <xref ref-type="disp-formula" rid="eq1">Eq. 1</xref>.</p>'
        '<disp-formula id="eq1"><label>(1)</label><caption><p>Publisher caption.</p></caption>'
        '<graphic id="image1" xlink:href="publisher_eq.jpg"><alt-text>Image description.</alt-text></graphic>'
        '</disp-formula><p>Narrative after.</p>'
    )
    equation = output["math"][0]
    asset = output["source_assets"][0]
    assert equation["format"] == "image_reference"
    assert equation["source"] == ""
    assert equation["id"] == asset["formula"]["id"] == "eq1"
    assert equation["label"] == asset["formula"]["label"] == "(1)"
    assert equation["caption"] == asset["formula"]["caption"] == "Publisher caption."
    assert equation["assets"][0]["alt"] == asset["alt"] == "Image description."
    assert equation["provenance"] == "article/body/disp-formula"
    assert asset["id"] == "image1"
    assert asset["provenance"] == "article/body/disp-formula/graphic"
    assert asset["source_href"] == "publisher_eq.jpg"
    assert asset["url"] is None
    assert equation["meaning_verified"] is asset["visual_meaning_verified"] is asset["downloaded"] is False
    assert output["images"] == output["links"] == []
    markdown = output["markdown"]
    assert '<a href="#eq1">Eq. 1</a>' in markdown
    parts = ['Narrative before', '<a id="eq1"></a>', 'source label: (1)', '<a id="image1"></a>',
             '`publisher_eq.jpg`', 'Publisher caption.', 'Narrative after']
    assert [markdown.index(part) for part in parts] == sorted(markdown.index(part) for part in parts)
    assert "not downloaded or interpreted" in markdown
    assert "[Formula text" not in markdown


def test_tex_mathml_and_text_expressions_still_select_existing_representation():
    result = render(
        '<p>Authored prose.</p>'
        '<disp-formula id="tex1"><alternatives><graphic xlink:href="tex-rendering.png"/>'
        '<tex-math>x+y</tex-math><mml:math><mml:mi>x</mml:mi></mml:math>'
        '</alternatives></disp-formula>'
        '<disp-formula id="mml1"><alternatives><mml:math><mml:mi>z</mml:mi></mml:math>'
        '<graphic xlink:href="mathml-rendering.png"/></alternatives></disp-formula>'
        '<disp-formula id="txt1"><graphic xlink:href="text-rendering.png"/>a+b</disp-formula>'
        '<disp-formula id="bad1"><label>(missing)</label><graphic xlink:href="  "/></disp-formula>'
    )
    math = result["math"]
    assert [item["format"] for item in math] == ["tex", "mathml", "text", "text"]
    assert math[0]["source"] == "x+y"
    assert math[0]["alternatives"][0]["format"] == "mathml"
    assert ">z<" in math[1]["source"]
    assert math[2]["source"] == "a+b"
    assert math[3]["source"] == "(missing)"
    assert result["source_assets"] == []
    assert "Formula image reference" not in result["markdown"]


def test_multiple_graphics_in_source_order_and_explicit_publisher_base():
    result = render(
        '<p>Source prose <inline-formula><alternatives>'
        '<inline-graphic xlink:href="first`file.png"/><graphic xlink:href="second.png" '
        'xml:base="https://publisher.example/assets/"/>'
        '</alternatives></inline-formula> resumes here.</p>'
    )
    assets = result["source_assets"]
    assert [item["source_href"] for item in assets] == ["first`file.png", "second.png"]
    assert [item["url"] for item in assets] == [None, "https://publisher.example/assets/second.png"]
    assert [row["url"] for row in result["resources"]] == ["https://publisher.example/assets/second.png"]
    assert all(row["downloaded"] is False for row in result["resources"])
    markdown = result["markdown"]
    assert markdown.index("``first`file.png``") < markdown.index("`second.png`") < markdown.index("resumes here")


def test_formula_caption_is_not_an_ordinary_figure_image_and_table_visit_deduplicates_asset():
    result = render(
        '<p>Primary prose.</p>'
        '<fig id="F1"><caption><p>Figure caption '
        '<inline-formula id="f-eq"><inline-graphic xlink:href="formula.png"/></inline-formula>'
        '</p></caption><graphic xlink:href="observed-figure.png"/></fig>'
        '<table-wrap id="T1"><caption><p>Table caption '
        '<disp-formula id="t-eq"><graphic xlink:href="table-formula.png"/></disp-formula>'
        '</p></caption><table><tr><td>One cell</td></tr></table></table-wrap>'
    )
    assert [image["href"] for image in result["figures"][0]["images"]] == ["observed-figure.png"]
    assert [image["href"] for image in result["tables"][0]["images"]] == ["table-formula.png"]
    assets = [asset for asset in result["source_assets"] if asset["source_href"] == "table-formula.png"]
    assert len(assets) == 1 and assets[0]["formula"]["id"] == "t-eq"
    assert "<td>One cell</td>" in result["tables"][0]["xml"]


def test_literal_hrefs_persist_past_both_structured_response_caps():
    count = 1003
    formulas = "".join(f'<disp-formula id="f{i}"><graphic xlink:href="img-{i}.jpg"/></disp-formula>'
                       for i in range(count))
    result = render("<p>Authored prose.</p>" + formulas)
    assert result["math_count"] == result["source_asset_count"] == count
    assert len(result["math"]) == 200 and result["math_truncated"] is True
    assert len(result["source_assets"]) == 1000 and result["source_assets_truncated"] is True
    assert re.findall(r"`(img-\d+\.jpg)`", result["markdown"]) == [f"img-{i}.jpg" for i in range(count)]


def saved(capture):
    raw_path = DATA / "raw" / f"{capture}.xml"
    page_path = DATA / "pages" / RUN / f"{capture}.json"
    if not (raw_path.is_file() and page_path.is_file()):
        pytest.skip("Saved expansion capture is not installed.")
    return raw_path.read_bytes(), json.loads(page_path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("capture", "count", "raw_sha"), [
    ("exp-54357af4c6d5d4011b42", 211, "70c68db35a086bd0c11bb66faa9ee86677f9dc6cf2452ef3b2b1921d01a969b0"),
    ("exp-e51e2fbe052d5dc1850d", 11, "39b760eeed85aeaf8393cf62c892f194c4d9842021bf7e1551548fd25122c26d"),
])
def test_actual_chemistry_images_retained_in_source_order(capture, count, raw_sha):
    raw, old = saved(capture)
    assert sha256(raw).hexdigest() == raw_sha
    root = etree.fromstring(raw, etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False))
    source_nodes = root.xpath(
        "//disp-formula[not(.//tex-math or .//*[local-name()='math'])]/graphic"
        "|//inline-formula[not(.//tex-math or .//*[local-name()='math'])]/inline-graphic"
    )
    source_hrefs = [node.get(XLINK) for node in source_nodes]
    assert len(source_hrefs) == count
    result = extract_pmc_efetch(raw, old["final_url"])
    assert all(href not in old["markdown"] for href in source_hrefs)
    expected = "`(" + "|".join(map(re.escape, source_hrefs)) + ")`"
    assert re.findall(expected, result["markdown"]) == source_hrefs
    structured = [record for record in result["source_assets"] if record.get("formula")]
    assert [record["source_href"] for record in structured] == source_hrefs
    for src, record in zip(source_nodes, structured, strict=True):
        assert record["id"] == src.get("id", "")
        assert record["formula"]["id"] == src.getparent().get("id")
        assert record["provenance"] == src.getroottree().getpath(src).removeprefix("/pmc-articleset/")
        assert record["formula"]["provenance"] == record["provenance"].rsplit("/", 1)[0]
        assert record["downloaded"] is record["visual_meaning_verified"] is False
        assert record["url"] is None
    assert result["math_count"] == old["math_count"]
    assert result["body_prose_hash"] == old["body_prose_hash"]
    assert result["body_hash"] == old["body_hash"]
    for key, fields in (("figures", ("id", "label", "caption", "images")),
                        ("tables", ("id", "label", "caption", "xml", "images"))):
        assert [tuple(item[field] for field in fields) for item in result[key]] == [
            tuple(item[field] for field in fields) for item in old[key]
        ]
    assert result["image_count"] == old["image_count"]


def test_actual_nested_supplement_is_already_present_in_current_media_rendering():
    raw, old = saved("exp-04f771a8a9fedb8381c4")
    assert sha256(raw).hexdigest() == "ac8486c48d62c5a713af782289c87dd9398a676ecc0703a9f67735549380eebc"
    result = extract_pmc_efetch(raw, old["final_url"])
    filename = "41598_2026_57381_MOESM1_ESM.pdf"
    source_asset = next(asset for asset in result["source_assets"] if asset["id"] == "MOESM1")
    assert source_asset == {
        "id": "MOESM1", "type": "media", "source_href": filename, "url": None,
        "alt": "", "downloaded": False, "provenance": "article/body/sec[5]/p/fig/media",
    }
    rendered = "Source asset: " + filename.replace("_", "\\_")
    assert rendered not in old["markdown"]
    assert result["markdown"].count(rendered) == 1
    assert '<a id="MOESM1"></a>\n\nSupplementary Information.\n\n' + rendered in result["markdown"]
