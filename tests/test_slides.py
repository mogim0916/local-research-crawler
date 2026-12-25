from io import BytesIO
import random
import re
import time
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from local_crawler.document_base import DocumentParseError
from local_crawler.odf_text import _NS as ODF_NS
from local_crawler.slides import _NS, _Shown, parse_odp, parse_pptx, reading_order

XMLNS = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in _NS.items() if prefix != "rel")
ODF_XMLNS = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in ODF_NS.items() if prefix != "xml")
TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def package(parts):
    target = BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return target.getvalue()


def rels(*rows):
    """Rows of (id, kind, target); an address with a scheme is outside the package."""
    return '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="{name}" Type="{TYPE}{kind}" Target="{target}"'
        + (' TargetMode="External"' if ":" in target else "") + "/>" for name, kind, target in rows) + "</Relationships>"


def run(text, settings="", inner=""):
    return f"<a:r><a:rPr {settings}>{inner}</a:rPr><a:t>{text}</a:t></a:r>"


def para(text, level=0, bullet=""):
    return f'<a:p><a:pPr lvl="{level}">{bullet}</a:pPr>{text if text.startswith("<") else run(text)}</a:p>'


def shape(*paragraphs, at=None, ph="", hidden="", style=""):
    place = f"<p:ph {ph}/>" if ph else ""
    where = "<p:spPr/>" if at is None else f'<p:spPr>{frame(at, "a:xfrm")}</p:spPr>'
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="1" name="x" {hidden}/><p:cNvSpPr/><p:nvPr>{place}</p:nvPr></p:nvSpPr>{where}'
            f"<p:txBody><a:bodyPr/><a:lstStyle>{style}</a:lstStyle>{''.join(paragraphs)}</p:txBody></p:sp>")


def frame(at, tag="p:xfrm"):
    return f'<{tag}><a:off x="{at[0]}" y="{at[1]}"/><a:ext cx="{at[2]}" cy="{at[3]}"/></{tag}>'


def graphic(data, at=(0, 500, 100, 100)):
    return ("<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id=\"2\" name=\"g\"/></p:nvGraphicFramePr>" + frame(at)
            + f"<a:graphic><a:graphicData>{data}</a:graphicData></a:graphic></p:graphicFrame>")


def tree(kind, *shapes, more="", attributes=""):
    return f"<p:{kind} {XMLNS} {attributes}><p:cSld><p:spTree>{''.join(shapes)}</p:spTree></p:cSld>{more}</p:{kind}>"


MASTER = tree("sldMaster", shape(ph='type="title"', at=(0, 0, 900, 100)), shape(ph='type="body" idx="1"', at=(0, 200, 900, 400)), more=(
    '<p:txStyles><p:bodyStyle><a:lvl1pPr><a:buChar char="•"/></a:lvl1pPr><a:lvl2pPr><a:buChar char="–"/></a:lvl2pPr></p:bodyStyle>'
    "<p:otherStyle/></p:txStyles>"))
LAYOUT = tree("sldLayout", shape(ph='type="title"'), shape(ph='idx="1"'), shape(
    ph='type="subTitle" idx="4"', at=(0, 700, 900, 50), style="<a:lvl1pPr><a:buNone/></a:lvl1pPr>"))


def pptx(*slides, order=None, extra=None, strict=False):
    """Slides are XML, or (XML, further relationship rows)."""
    parts = {"[Content_Types].xml": "<Types/>", "_rels/.rels": rels(("r1", "officeDocument", "ppt/presentation.xml")),
             "ppt/slideLayouts/l1.xml": LAYOUT, "ppt/slideLayouts/_rels/l1.xml.rels": rels(("r1", "slideMaster", "../slideMasters/m1.xml")),
             "ppt/slideMasters/m1.xml": MASTER, "ppt/slideMasters/_rels/m1.xml.rels": rels(("r1", "slideLayout", "../slideLayouts/l1.xml"))}
    rows = []
    for number, slide in enumerate(slides, 1):
        xml, more = slide if isinstance(slide, tuple) else (slide, ())
        parts[f"ppt/slides/slide{number}.xml"] = xml
        parts[f"ppt/slides/_rels/slide{number}.xml.rels"] = rels(("rL", "slideLayout", "../slideLayouts/l1.xml"), *more)
        rows.append((f"s{number}", "slide", f"slides/slide{number}.xml"))
    parts["ppt/_rels/presentation.xml.rels"] = rels(*rows)
    order = order or range(1, len(slides) + 1)
    parts["ppt/presentation.xml"] = (f"<p:presentation {XMLNS}><p:sldIdLst>" + "".join(f'<p:sldId id="{256 + n}" r:id="s{n}"/>' for n in order)
                                     + '</p:sldIdLst><p:sldSz cx="1000" cy="800"/></p:presentation>')
    parts |= extra or {}
    if strict:
        parts = {name: re.sub(r"http://schemas\.openxmlformats\.org/(presentationml|drawingml|officeDocument)/2006/",
                              r"http://purl.oclc.org/ooxml/\1/", text) for name, text in parts.items()}
    return package(parts)


def title(text):
    return shape(para(text), ph='type="title"')


def read(*slides, **more):
    return parse_pptx(pptx(*slides, **more))["markdown"]


def failure(content, parse=parse_pptx):
    with pytest.raises(DocumentParseError) as caught:
        parse(content)
    return caught.value.code


def test_slides_come_in_the_order_of_the_presentation_and_hidden_ones_are_counted():
    page = parse_pptx(pptx(tree("sld", title("마지막")), tree("sld", title("비밀"), attributes='show="0"'),
                           tree("sld", shape(para("no title"), at=(0, 0, 1, 1))), order=[3, 2, 1, 3]))
    assert page["markdown"] == "## Slide 1\n\nno title\n\n## Slide 3: 마지막"
    assert page["quality"]["unsupported_elements"] == {"hidden_slide": 1, "missing_slide": 1}
    assert "hidden_slide (1)" in page["warnings"][-1] and page["title"] == "마지막" and page["slide_count"] == 4


def test_text_levels_are_lists_with_the_bullets_that_layout_and_master_give():
    body = shape(para("one"), para("two", 1), para("  "), para("plain", 0, "<a:buNone/>"), para("three"), ph='idx="1"')
    sub = shape(para("Subtitle"), ph='type="subTitle" idx="4"')
    box = shape(para("free"), para("deeper", 1), at=(0, 780, 10, 10))
    assert read(tree("sld", box, sub, body, title("T"))) == (
        "## Slide 1: T\n\n- one\n  - two\n\nplain\n\n- three\n\nSubtitle\n\nfree\n\n- deeper")


def test_automatic_numbers_are_the_shown_ones():
    def auto(kind, start=""):
        return f'<a:buAutoNum type="{kind}" {start}/>'
    body = shape(para("a", 0, auto("arabicPeriod")), para("b", 1, auto("alphaLcParenR")), para("c", 1, auto("alphaLcParenR")),
                 para("d", 0, auto("arabicPeriod")), para("e", 1, auto("alphaLcParenR")), para("f", 0, auto("circleNumDbPlain", 'startAt="3"')),
                 para("g", 0, auto("romanUcParenBoth")), ph='idx="1"')
    assert read(tree("sld", body)).split("\n")[2:] == [
        "1. a", "   - a) b", "   - b) c", "2. d", "   - a) e", "- ③ f", "- (I) g"]


def test_shapes_are_read_from_the_top_left_and_groups_stay_together():
    def at(text, x, y, w=100, h=50):
        return shape(para(text), at=(x, y, w, h))
    group = ('<p:grpSp><p:nvGrpSpPr><p:cNvPr id="3" name="g"/></p:nvGrpSpPr><p:grpSpPr>' + frame((400, 300, 300, 300), "a:xfrm") + "</p:grpSpPr>"
             + at("G2", 0, 60) + at("G1", 0, 0) + "</p:grpSp>")
    assert read(tree("sld", at("foot", 0, 700, 900), group, at("right", 500, 105), at("left", 0, 100), at("L1", 0, 310), at("L2", 0, 420), title("T"))
                ).split("\n\n")[1:] == ["left", "right", "L1", "L2", "G1", "G2", "foot"]


def test_reading_order_of_columns_overlaps_and_many_boxes():
    assert reading_order([(50, 0, 90, 100), (0, 0, 40, 30), (0, 40, 40, 100)]) == [1, 2, 0]
    assert reading_order([None, (0, 20, 100, 30), (0, 0, 100, 25)]) == [2, 1, 0]
    stairs = [(i, i, i + 50, i + 50) for i in range(3000)]
    assert reading_order(stairs[::-1]) == list(range(2999, -1, -1))
    assert reading_order(stairs[:1000]) == list(range(1000))


def test_tables_with_merged_cells_and_a_header_row():
    def cell(text, more=""):
        return f"<a:tc {more}><a:txBody>{para(text)}</a:txBody></a:tc>"
    merged = ('<a:tbl><a:tblPr/><a:tr>' + cell("구분", 'rowSpan="2"') + cell("점수", 'gridSpan="2"') + cell("", 'hMerge="1"') + "</a:tr><a:tr>"
              + cell("", 'vMerge="1"') + cell("1,234.5") + cell("−3%") + "</a:tr></a:tbl>")
    plain = '<a:tbl><a:tblPr firstRow="1"/><a:tr>' + cell("a") + cell("b") + "</a:tr><a:tr>" + cell("1") + cell("2") + "</a:tr></a:tbl>"
    assert read(tree("sld", graphic(merged), graphic(plain, (0, 700, 9, 9)))) == (
        '## Slide 1\n\n<table>\n<tr><td rowspan="2">구분</td><td colspan="2">점수</td></tr>\n<tr><td>1,234.5</td><td>−3%</td></tr>\n</table>'
        "\n\n| a | b |\n| --- | --- |\n| 1 | 2 |")


def cache(kind, values, code=""):
    return f"<c:{kind}Ref><c:{kind}Cache>" + (f"<c:formatCode>{code}</c:formatCode>" if code else "") + "".join(
        f'<c:pt idx="{i}"><c:v>{value}</c:v></c:pt>' for i, value in enumerate(values)) + f"</c:{kind}Cache></c:{kind}Ref>"


def chart(series, heading="매출"):
    return (f"<c:chartSpace {XMLNS}><c:chart><c:title><c:tx><c:rich>{para(heading)}</c:rich></c:tx></c:title><c:plotArea><c:barChart>"
            + "".join(f"<c:ser><c:tx>{cache('str', [name])}</c:tx><c:cat>{labels}</c:cat><c:val>{values}</c:val></c:ser>"
                      for name, labels, values in series) + "</c:barChart></c:plotArea></c:chart></c:chartSpace>")


def test_a_chart_is_its_title_and_the_table_of_its_cached_numbers():
    years = cache("num", [43831, 44197], "yyyy&quot;년&quot; m&quot;월&quot;")
    xml = chart([("서울", years, cache("num", ["0.253", "0.3"], "0.0%")), ("부산", years, cache("num", ["1234.5"], "#,##0.00"))])
    slide = tree("sld", graphic('<c:chart r:id="c1"/>')), [("c1", "chart", "../charts/chart1.xml")]
    assert read(slide, extra={"ppt/charts/chart1.xml": xml}) == (
        "## Slide 1\n\n매출\n\n|  | 서울 | 부산 |\n| --- | --- | --- |\n| 2020년 1월 | 25.3% | 1,234.50 |\n| 2021년 1월 | 30.0% |  |")
    page = parse_pptx(pptx((tree("sld", title("T"), slide[0].split("<p:spTree>")[1].split("</p:spTree>")[0]), slide[1]),
                           extra={"ppt/charts/chart1.xml": chart([("x", "", "")])}))
    assert page["markdown"] == "## Slide 1: T" and page["quality"]["unsupported_elements"] == {"chart": 1, "chart_series": 1}


@pytest.mark.parametrize("value, code, shown", [
    ("0.30000000000000004", "General", "0.30000000000000004"), ("2.5", "0", "3"), ("-1234567", "#,##0_);(#,##0)", "-1,234,567"),
    ("44197", "yyyy-mm-dd", "2021-01-01"), ("44197", "[$-412]mmm yyyy", "2021-01-01"), ("12", '0.0"배"', "12"), ("n/a", "0.0", "n/a"),
    ("1e400", "0.00", "1e400"), ("NaN", "0%", "NaN"), ("99999999999", "yyyy", "99999999999")])
def test_stored_numbers_are_shown_as_their_format_shows_them_or_as_stored(value, code, shown):
    assert _Shown(False).text(value, code) == shown


def test_smartart_text_is_an_outline_and_circles_end():
    def point(name, text, kind="node"):
        return f'<dgm:pt modelId="{name}" type="{kind}"><dgm:t>{para(text)}</dgm:t></dgm:pt>'
    data = (f"<dgm:dataModel {XMLNS}><dgm:ptLst>" + point("d", "", "doc") + point("b", "둘") + point("a", "하나") + point("c", "하나-1")
            + point("x", "loop1") + point("y", "loop2") + point("p", "pres", "pres") + "</dgm:ptLst><dgm:cxnLst>" + "".join(
                f'<dgm:cxn srcId="{s}" destId="{d}" srcOrd="{o}"/>' for s, d, o in ("da0", "db1", "ac0", "ca0", "xy0", "yx0"))
            + "</dgm:cxnLst></dgm:dataModel>")
    slide = tree("sld", graphic('<dgm:relIds r:dm="d1"/>')), [("d1", "diagramData", "../diagrams/data1.xml")]
    assert read(slide, extra={"ppt/diagrams/data1.xml": data}) == "## Slide 1\n\n- 하나\n  - 하나-1\n- 둘\n- loop1\n  - loop2"


def test_notes_links_raised_digits_breaks_and_formulas():
    link = '<a:hlinkClick r:id="h1"/>'
    text = ("<a:p>" + run("See ") + run("the ", inner=link) + run("site", 'b="1"', link) + run(" bad", inner='<a:hlinkClick r:id="h2"/>')
            + "<a:br/>" + run("x10") + run("6", 'baseline="30000"') + run("à", inner='<a:sym typeface="Wingdings"/>') + run("v", inner='<a:latin typeface="Wingdings"/>')
            + "<mc:AlternateContent><mc:Choice><a14:m><m:oMath><m:r><m:t>E=mc²</m:t></m:r></m:oMath></a14:m></mc:Choice><mc:Fallback>"
            + run("picture") + "</mc:Fallback></mc:AlternateContent></a:p>")
    notes = tree("notes", shape(para("말할 내용"), para("둘째", 1), ph='type="body" idx="1"'), shape(para("7"), ph='type="sldNum"'))
    page = parse_pptx(pptx((tree("sld", shape(text, at=(0, 0, 9, 9))), [
        ("h1", "hyperlink", "https://example.org/a"), ("h2", "hyperlink", "file:///c:/x"), ("n", "notesSlide", "../notesSlides/n1.xml")]),
        extra={"ppt/notesSlides/n1.xml": notes}))
    assert page["markdown"] == ("## Slide 1\n\nSee [the site](https://example.org/a) bad  \nx10⁶→❖E=mc²\n\nNotes:\n\n말할 내용\n\n둘째")
    assert page["links"] == [{"url": "https://example.org/a", "text": "the site"}]
    assert page["quality"]["unsupported_elements"] == {"equation": 1}


def test_what_the_audience_does_not_see_is_left_out():
    comments = f"<p:cmLst {XMLNS}><p:cm/><p:cm/></p:cmLst>"
    picture = '<p:pic><p:nvPicPr><p:cNvPr id="1" name="p"/><p:nvPr>{}</p:nvPr></p:nvPicPr></p:pic>'
    slide = tree("sld", title("T"), shape(para("ghost"), at=(0, 0, 9, 9), hidden='hidden="1"'), shape(para("outside"), at=(2000, 0, 9, 9)),
                 shape(para("2020-01-01"), ph='type="dt" idx="10"'), shape(para("foot"), ph='type="ftr" idx="11"'), shape(para("3"), ph='type="sldNum" idx="12"'),
                 picture.format(""), picture.format('<a:videoFile r:link="v"/>'), graphic("<p:oleObj/>"),
                 "<mc:AlternateContent><mc:Choice>" + shape(para("new"), at=(0, 9, 9, 9)) + "</mc:Choice><mc:Fallback>"
                 + shape(para("old"), at=(0, 9, 9, 9)) + "</mc:Fallback></mc:AlternateContent>")
    page = parse_pptx(pptx((slide, [("c", "comments", "../comments/c1.xml")]), extra={"ppt/comments/c1.xml": comments}))
    assert page["markdown"] == "## Slide 1: T\n\nnew"
    assert page["quality"]["unsupported_elements"] == {
        "comment": 2, "hidden_shape": 1, "image": 1, "media": 1, "object": 1, "off_slide_shape": 1}


def test_strict_files_and_properties():
    core = (f'<cp:coreProperties {XMLNS}><dc:title>발표</dc:title><dc:creator>김철수</dc:creator>'
            "<dcterms:created>2020-01-02T00:00:00Z</dcterms:created></cp:coreProperties>")
    page = parse_pptx(pptx(tree("sld", shape(para("x"), ph='idx="1"')), extra={"docProps/core.xml": core}, strict=True))
    assert (page["markdown"], page["title"], page["authors"], page["created_at"], page["published_at"]) == (
        "## Slide 1\n\n- x", "발표", ["김철수"], "2020-01-02T00:00:00Z", None)


def test_broken_hostile_and_protected_files():
    started = time.process_time()
    good = pptx(tree("sld", title("x")))
    assert failure(good[:-40]) == failure(good[:200]) == failure(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") == "unsupported_format"
    assert failure(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "EncryptedPackage".encode("utf-16-le")) == "encrypted_document"
    assert failure(package({"ppt/presentation.xml": "<a/>"})) == "unsupported_format"
    assert failure(pptx(tree("sld", title("x"))[:-9])) == "unsupported_format"
    assert failure(pptx(tree("sld", "<p:grpSp>" * 10_000 + title("x") + "</p:grpSp>" * 10_000))) == "parser_limit"
    assert failure(pptx(tree("sld", "<p:grpSp>" * 60 + title("x") + "</p:grpSp>" * 60))) == "parser_limit"
    assert read(tree("sld", "<p:grpSp>" * 30 + title("x") + "</p:grpSp>" * 30)) == "## Slide 1: x"
    # A layout that is its own master, a slide that is its own notes and chart.
    own = {"ppt/slideLayouts/_rels/l1.xml.rels": rels(("r1", "slideMaster", "l1.xml"))}
    me = tree("sld", title("x"), graphic('<c:chart r:id="c"/>'), shape(para("body"), ph='type="body"')), [
        ("c", "chart", "slide1.xml"), ("n", "notesSlide", "slide1.xml")]
    assert read(me, extra=own) == "## Slide 1: x\n\nbody\n\nNotes:\n\nbody"
    many = graphic('<c:chart r:id="c"/>') * 50_000
    big = chart([("s", cache("num", range(2000)), cache("num", range(2000)))])
    assert failure(pptx((tree("sld", many), [("c", "chart", "../c.xml")]), extra={"ppt/c.xml": big})) == "parser_limit"
    assert time.process_time() - started < 30


def test_random_damage_never_raises_anything_else():
    random.seed(3)
    slide = tree("sld", title("T"), shape(para("a", 1, '<a:buAutoNum type="arabicPeriod" startAt="2"/>'), ph='idx="1"', at=(1, 2, 3, 4)),
                 graphic('<c:chart r:id="c"/>'))
    pool = ["1", "2", "a:p", "a:pPr", "p:sp", "p:ph", "idx", "c:pt", "c:v", "c:ser", "a:off", "r:id", "type", "General"]
    for _ in range(400):
        damaged = []
        for text in (slide, chart([("s", cache("str", "ab"), cache("num", [1, 2], "General"))])):
            for _ in range(random.randint(0, 3)):
                text = text.replace(random.choice(pool), random.choice([*pool, "-9999999999", "", "x y"]), random.randint(1, 30))
            damaged.append(text)
        try:
            parse_pptx(pptx((damaged[0], [("c", "chart", "../c.xml")]), extra={"ppt/c.xml": damaged[1]}))
        except DocumentParseError:
            pass


def test_three_hundred_slides_in_under_five_seconds():
    slide = tree("sld", title("제목"), *(shape(*(para(f"내용 {n}", n % 3) for n in range(8)), ph='idx="1"') for _ in range(2)),
                 *(shape(para("상자"), at=(n * 10, n * 7, 50, 20)) for n in range(8)))
    content = pptx(*[slide] * 300)
    started = time.process_time()
    assert parse_pptx(content)["markdown"].count("상자") == 2400
    assert time.process_time() - started < 5


# -- OpenDocument ------------------------------------------------------------------------

def odp(*pages, styles=""):
    return package({"content.xml": f"<office:document-content {ODF_XMLNS}><office:automatic-styles>{styles}</office:automatic-styles>"
                    f"<office:body><office:presentation>{''.join(pages)}</office:presentation></office:body></office:document-content>"})


def box(text, at=None, role="", more=""):
    where = "" if at is None else f'svg:x="{at[0]}cm" svg:y="{at[1]}cm" svg:width="5cm" svg:height="10mm"'
    kind = f'presentation:class="{role}"' if role else ""
    text = text if text.startswith("<") else f"<text:p>{text}</text:p>"
    return f"<draw:frame {where} {kind} {more}><draw:text-box>{text}</draw:text-box></draw:frame>"


def test_an_opendocument_presentation_reads_the_same_way():
    def item(text, inner=""):
        return f"<text:list-item><text:p>{text}</text:p>{inner}</text:list-item>"
    outline = "<text:list>" + item("one", "<text:list>" + item("two") + "</text:list>") + item("three") + "</text:list>"
    table = ("<draw:frame svg:x=\"0cm\" svg:y=\"15cm\"><table:table><table:table-row><table:table-cell><text:p>1.5</text:p></table:table-cell><table:table-cell>"
             "<text:p>2</text:p></table:table-cell></table:table-row></table:table><draw:image/></draw:frame>")
    first = ("<draw:page>" + table + box("right", (10, 9)) + box("left", (0, 9.1)) + box(outline, (0, 3), "outline") + box("제목", (0, 0), "title")
             + box("empty", (0, 1), "subtitle", 'presentation:placeholder="true"') + box("7", (0, 19), "page-number")
             + '<draw:g>' + box("g2", (5, 17)) + box("g1", (0, 17)) + '</draw:g><draw:custom-shape draw:transform="rotate (1) translate (1cm 18cm)">'
             "<text:p>shape</text:p></draw:custom-shape><presentation:notes><draw:page-thumbnail/>" + box("말", role="notes") + box("7") + "</presentation:notes></draw:page>")
    hidden = '<draw:page draw:style-name="dp1">' + box("secret", (0, 0)) + "</draw:page>"
    style = ('<style:style style:name="dp1" style:family="drawing-page"><style:drawing-page-properties presentation:visibility="hidden"/>'
             "</style:style>")
    page = parse_odp(odp(first, hidden, "<draw:page>" + box("끝") + "</draw:page>", styles=style))
    assert page["markdown"] == ("## Slide 1: 제목\n\n- one\n  - two\n- three\n\nleft\n\nright\n\n|  |  |\n| --- | --- |\n| 1.5 | 2 |\n\ng1\n\ng2\n\nshape"
                                "\n\nNotes:\n\n말\n\n## Slide 3\n\n끝")
    assert page["quality"]["unsupported_elements"] == {"hidden_slide": 1} and page["title"] == "제목"


def test_a_text_document_is_no_presentation():
    xml = f"<office:document-content {ODF_XMLNS}><office:body><office:text/></office:body></office:document-content>"
    assert failure(package({"content.xml": xml}), parse_odp) == "unsupported_format"
    assert failure(odp("<draw:page>" + "<draw:g>" * 10_000 + "</draw:g>" * 10_000 + "</draw:page>"), parse_odp) == "parser_limit"
