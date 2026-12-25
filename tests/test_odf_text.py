from io import BytesIO
import random
import time
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from local_crawler.document_base import DocumentParseError
from local_crawler.odf_text import _NS, parse_odt

XMLNS = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in _NS.items() if prefix != "xml")
LIST_STYLES = """
<text:list-style style:name="L1">
 <text:list-level-style-number text:level="1" style:num-format="1" style:num-suffix="."/>
 <text:list-level-style-number text:level="2" style:num-format="가, 나, 다, ..." style:num-suffix="."/>
 <text:list-level-style-number text:level="3" style:num-format="1" text:display-levels="3" style:num-suffix=")"/>
</text:list-style>
<text:list-style style:name="LB"><text:list-level-style-bullet text:level="1" text:bullet-char="•"/></text:list-style>
<text:list-style style:name="LN"><text:list-level-style-number text:level="1" style:num-format=""/></text:list-style>
<text:list-style style:name="LC"><text:list-level-style-number text:level="1" style:num-format="①, ②, ③, ..."/></text:list-style>
"""
STYLES = """
<style:style style:name="Sup" style:family="text"><style:text-properties style:text-position="super 58%"/></style:style>
<style:style style:name="Low" style:family="text"><style:text-properties style:text-position="-33% 58%"/></style:style>
<style:style style:name="Hid" style:family="text"><style:text-properties text:display="none"/></style:style>
<style:style style:name="HidP" style:family="paragraph" style:parent-style-name="HidBase"/>
<style:style style:name="HidBase" style:family="paragraph" style:parent-style-name="HidP"><style:text-properties text:display="none"/></style:style>
<style:style style:name="P9" style:family="paragraph" style:parent-style-name="Title"/>
<style:style style:name="Title" style:family="paragraph"/>
"""


def package(parts, *, compression=ZIP_DEFLATED):
    target = BytesIO()
    with ZipFile(target, "w", compression) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return target.getvalue()


def content_xml(body, *, kind="text", styles=""):
    return (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {XMLNS}><office:automatic-styles>'
            f"{STYLES}{LIST_STYLES}{styles}</office:automatic-styles><office:body><office:{kind}>{body}</office:{kind}>"
            "</office:body></office:document-content>")


def odt(body, **parts):
    return package({"mimetype": "application/vnd.oasis.opendocument.text", "content.xml": content_xml(body),
                    **{name.replace("__", "/").replace("_xml", ".xml"): text for name, text in parts.items()}})


def read(body, **parts):
    return parse_odt(odt(body, **parts))["markdown"]


def p(text, style=""):
    return f'<text:p text:style-name="{style}">{text}</text:p>'


def cell(text, more=""):
    return f"<table:table-cell {more}>{p(text) if text else ''}</table:table-cell>"


def table(*rows):
    return "<table:table>" + "".join(f"<table:table-row>{row}</table:table-row>" for row in rows) + "</table:table>"


def failure(content):
    with pytest.raises(DocumentParseError) as caught:
        parse_odt(content)
    return caught.value.code


def test_headings_titles_spaces_tabs_and_raised_digits():
    body = (p("연간 보고서", "P9") + '<text:h text:outline-level="2">1장  개요\n </text:h>'
            + p('a<text:s text:c="3"/>b<text:tab/>c<text:line-break/>10<text:span text:style-name="Sup">6</text:span> '
                'CO<text:span text:style-name="Low">2</text:span>'))
    page = parse_odt(odt(body))
    assert page["markdown"] == "# 연간 보고서\n\n## 1장 개요\n\na   b\tc  \n10⁶ CO₂"
    assert page["title"] == "연간 보고서"


def test_heading_numbers_come_from_the_outline_style():
    styles = (f'<office:document-styles {XMLNS}><office:styles><text:outline-style style:name="Outline">'
              '<text:outline-level-style text:level="1" style:num-format="I" style:num-suffix="."/>'
              '<text:outline-level-style text:level="2" style:num-format="1" text:display-levels="2"/>'
              "</text:outline-style></office:styles></office:document-styles>")
    body = "".join(f'<text:h text:outline-level="{level}">{text}</text:h>'
                   for level, text in ((1, "A"), (2, "B"), (2, "C"), (1, "D"), (2, "E"), (3, "F")))
    assert read(body, styles_xml=styles) == "# I. A\n\n## I.1 B\n\n## I.2 C\n\n# II. D\n\n## II.1 E\n\n### F"


def test_lists_show_their_numbers_continue_and_nest():
    def item(text, inner="", more=""):
        return f"<text:list-item {more}>{p(text)}{inner}</text:list-item>"
    body = ('<text:list xml:id="a" text:style-name="L1">'
            + item("one", p("still one") + "<text:list>" + item("ga") + item("na", "<text:list>" + item("deep") + "</text:list>") + "</text:list>")
            + "<text:list-header>" + p("no number") + "</text:list-header>" + item("two") + "</text:list>" + p("between")
            + '<text:list text:continue-list="a" text:style-name="L1">' + item("three") + item("seven", more='text:start-value="7"')
            + '</text:list><text:list text:style-name="L1">' + item("again") + '</text:list><text:list text:style-name="LB">'
            + item("dot") + '</text:list><text:list text:style-name="LN">' + item("bare")
            + '</text:list><text:list text:style-name="LC">' + item("ring") + "</text:list>")
    assert read(body) == (
        "1. one\n\n   still one\n   - 가. ga\n   - 나. na\n     - 1.나.1) deep\n\n   no number\n2. two\n\nbetween\n\n"
        "3. three\n7. seven\n\n1. again\n\n- dot\n\nbare\n\n- ① ring")


def test_tables_with_merged_repeated_and_covered_cells():
    body = table(cell("항목", 'table:number-rows-spanned="2"') + cell("값", 'table:number-columns-spanned="2"') + "<table:covered-table-cell/>",
                 "<table:covered-table-cell/>" + cell("1,234.50", 'table:number-columns-repeated="2"'))
    assert read(body) == ('<table>\n<tr><td rowspan="2">항목</td><td colspan="2">값</td></tr>\n'
                          "<tr><td>1,234.50</td><td>1,234.50</td></tr>\n</table>")
    header = "<table:table><table:table-header-rows><table:table-row>" + cell("a") + cell("b") + (
        "</table:table-row></table:table-header-rows><table:table-row>" + cell("") + cell("2")
        + '</table:table-row><table:table-row table:number-rows-repeated="2">' + cell("3") + cell("4")
        + "</table:table-row></table:table>")
    assert read(header) == "| a | b |\n| --- | --- |\n|  | 2 |\n| 3 | 4 |\n| 3 | 4 |"


def test_a_million_empty_cells_are_nothing_and_a_million_full_ones_are_refused():
    many = 'table:number-columns-repeated="1000000"'
    rows = '<table:table-row table:number-rows-repeated="1000000">' + cell("", many) + "</table:table-row>"
    body = "<table:table><table:table-row>" + cell("a") + cell("b") + cell("", many) + "</table:table-row>" + rows + "</table:table>"
    assert read(body) == "|  |  |\n| --- | --- |\n| a | b |"
    assert failure(odt(table(cell("x", many)))) == "parser_limit"
    assert failure(odt(table(cell("", many) + cell("x")))) == "parser_limit"
    assert failure(odt(rows.join(("<table:table>", "<table:table-row>" + cell("x") + "</table:table-row></table:table>")))) == "parser_limit"
    assert failure(odt(p('<text:s text:c="999999999"/>x'))) == "parser_limit"


def test_a_frame_table_is_text_and_a_table_in_a_cell_keeps_its_cells_apart():
    assert read(table(cell("only") .replace("</text:p>", "</text:p>" + p("two")))) == "only\n\ntwo"
    inner = cell("").replace("></table:", ">" + table(cell("i1") + cell("i2")) + "</table:")
    assert read(table(inner + cell("right"))) == "|  |  |\n| --- | --- |\n| i1 \\| i2 | right |"


def note(kind, mark, text):
    return (f'<text:note text:note-class="{kind}"><text:note-citation>{mark}</text:note-citation><text:note-body>'
            f"{p(text)}</text:note-body></text:note>")


def test_notes_links_ruby_and_fields():
    body = p("본문" + note("footnote", "1", "첫 각주") + " x" + note("endnote", "i", "끝") + note("footnote", "1", "again") + note("footnote", "*", "star")
             + ' <text:a xlink:href="https://example.org/(a">the <text:span>site</text:span></text:a> '
             '<text:a xlink:href="javascript:x()">bad</text:a> <text:ruby><text:ruby-base>漢字</text:ruby-base><text:ruby-text>한자'
             "</text:ruby-text></text:ruby> <text:page-number>7</text:page-number>")
    page = parse_odt(odt(body))
    assert page["markdown"] == ("본문[^1] x[^i][^3][^4] [the site](https://example.org/%28a) bad 漢字(한자) 7\n\n"
                                "[^1]: 첫 각주\n\n[^i]: 끝\n\n[^3]: again\n\n[^4]: star")
    assert page["links"] == [{"url": "https://example.org/%28a", "text": "the site"}]


def test_what_nobody_sees_is_left_out_and_counted():
    body = ('<text:tracked-changes><text:changed-region><text:deletion>' + p("deleted") + "</text:deletion></text:changed-region></text:tracked-changes>"
            + p('seen<text:span text:style-name="Hid">secret</text:span><office:annotation>' + p("note") + "</office:annotation>"
                '<text:hidden-text text:is-hidden="true" text:string-value="x">hidden field</text:hidden-text>')
            + p("whole", "HidP") + '<text:section text:display="none">' + p("section") + '</text:section><text:section text:name="s">' + p("open")
            + "</text:section>" + p('<draw:frame><draw:image xlink:href="Pictures/1.png"/></draw:frame>'))
    styles = (f'<office:document-styles {XMLNS}><office:master-styles><style:master-page><style:header>{p("top")}</style:header><style:footer>'
              f"{p('')}</style:footer></style:master-page></office:master-styles></office:document-styles>")
    page = parse_odt(odt(body, styles_xml=styles))
    assert page["markdown"] == "seen\n\nopen"
    assert page["quality"]["unsupported_elements"] == {"comment": 1, "deleted_text": 1, "header": 1, "hidden_text": 4, "image": 1}


def test_an_index_is_kept_once_and_text_boxes_follow_their_paragraph():
    body = ('<text:table-of-content><text:table-of-content-source><text:index-title-template>Template</text:index-title-template>'
            "</text:table-of-content-source><text:index-body><text:index-title>" + p("차례") + "</text:index-title>"
            + p('<text:a xlink:href="#x">1장<text:tab/>3</text:a>') + "</text:index-body></text:table-of-content>"
            + p("before <draw:frame><draw:text-box>" + p("boxed") + "</draw:text-box></draw:frame>after"))
    assert read(body) == "차례\n\n1장\t3\n\nbefore after\n\nboxed"


def test_charts_give_their_data_and_formulas_their_characters():
    chart = (f"<office:document-content {XMLNS}><office:body><office:chart><chart:chart><chart:title>{p('Sales')}</chart:title>"
             "<table:table><table:table-header-rows><table:table-row>" + cell("") + cell("2020") + "</table:table-row></table:table-header-rows>"
             "<table:table-rows><table:table-row>" + cell("서울") + cell("12.5") + "</table:table-row></table:table-rows></table:table>"
             "</chart:chart></office:chart></office:body></office:document-content>")
    math = f'<math:math {XMLNS}><math:mi>x</math:mi><math:mo>=</math:mo><math:mn>2</math:mn><math:annotation>x = 2</math:annotation></math:math>'
    body = p('<draw:frame><draw:object xlink:href="./Object 1"/><draw:image/></draw:frame>') + p(
        '<draw:frame><draw:object xlink:href="./Object 2"/></draw:frame>') + p('<draw:frame><draw:object xlink:href="../../x"/></draw:frame>')
    page = parse_odt(package({"content.xml": content_xml(body), "Object 1/content.xml": chart, "Object 2/content.xml": math}))
    assert page["markdown"] == "Sales\n\n|  | 2020 |\n| --- | --- |\n| 서울 | 12.5 |\n\nx = 2"
    assert page["quality"]["unsupported_elements"] == {"equation": 1, "object": 1}


def test_symbol_fonts_and_lists_that_go_on_in_the_next_list():
    style = "".join(f'<style:style style:name="{name}" style:family="text"><style:text-properties {font}/></style:style>' for name, font in (
        ("W", "fo:font-family=\"'Wingdings'\""), ("S", 'style:font-name="Symbol"')))
    one = '<text:list text:style-name="LB"><text:list-item>{}</text:list-item></text:list>'
    body = p('<text:span text:style-name="W">v</text:span> a <text:span text:style-name="S">m</text:span>g') + one.format(p("x")) + one.format(
        one.format(p("y"))) + one.format(p("z"))
    assert parse_odt(package({"content.xml": content_xml(body, styles=style)}))["markdown"] == "❖ a μg\n\n- x\n  - y\n- z"


def test_properties_give_title_author_and_dates_but_no_publication_date():
    meta = (f"<office:document-meta {XMLNS}><office:meta><dc:title>제목</dc:title><meta:initial-creator>김철수</meta:initial-creator>"
            "<dc:creator>other</dc:creator><meta:creation-date>2020-01-02T03:04:05</meta:creation-date></office:meta></office:document-meta>")
    page = parse_odt(odt(p("x"), meta_xml=meta))
    assert (page["title"], page["authors"], page["created_at"], page["published_at"]) == ("제목", ["김철수"], "2020-01-02T03:04:05", None)
    untitled = parse_odt(odt('<text:h>첫 장</text:h>', meta_xml=meta.replace("제목", "3")))
    assert (untitled["title"], untitled["title_provenance"]) == ("첫 장", "odt first heading")


def test_unsafe_encrypted_and_damaged_packages_are_refused():
    good = odt(p("x"))
    assert failure(good[:-30]) == failure(good[:100]) == failure(b"PK\x03\x04") == failure(b"") == "unsupported_format"
    assert failure(package({"other.xml": "<a/>"})) == "unsupported_format"
    encrypted = (f'<manifest:manifest {XMLNS}><manifest:file-entry manifest:full-path="content.xml"><manifest:encryption-data/>'
                 "</manifest:file-entry></manifest:manifest>")
    assert failure(odt(p("x"), **{"META-INF__manifest_xml": encrypted})) == "encrypted_document"
    entity = '<!DOCTYPE a [<!ENTITY e "boom">]>' + content_xml(p("&e;")).split("?>", 1)[1]
    assert failure(package({"content.xml": entity})) == "unsupported"
    assert failure(package({"content.xml": ('<?xml version="1.0" encoding="UTF-16"?>' + entity).encode("utf-16")})) == "unsupported"
    assert failure(package({"content.xml": '<?xml version="1.0" encoding="utf-7"?>' + entity})) == "unsupported"
    assert failure(package({"content.xml": content_xml(p("x"))[:-40]})) == "unsupported_format"
    assert failure(package({"content.xml": content_xml(p("x")), "../evil": "x"})) == "unsupported"
    assert failure(package({"content.xml": content_xml(p(""))})) == "empty"


def test_hostile_size_and_depth_end_quickly():
    started = time.process_time()
    deep = '<text:section>' * 10_000 + p("x") + "</text:section>" * 10_000
    assert failure(odt(deep)) == "parser_limit"
    assert failure(odt("<text:section>" * 240 + "<text:p>" + "<text:span>" * 1700 + "x" + "</text:span>" * 1700 + "</text:p>" + "</text:section>" * 240)) == "parser_limit"
    assert failure(odt("<text:p/>" * 2_100_000)) == "parser_limit"
    assert failure(odt(p("x"), content_xml="<a>" + " " * 70_000_000 + "</a>")) == "parser_limit"
    assert failure(odt(p("가" * 2_100_000))) == "parser_limit"
    itself = p('<draw:frame><draw:object xlink:href="./"/></draw:frame>') + p("x")
    assert read(itself) == "x"
    assert time.process_time() - started < 30


def test_random_damage_never_raises_anything_else():
    random.seed(7)
    whole = content_xml(table(cell("a", 'table:number-rows-spanned="2"') + cell("b")) + p("x" + note("footnote", "1", "n"))
                        + '<text:list text:style-name="L1"><text:list-item>' + p("i") + "</text:list-item></text:list>")
    words = ["99999999999", "-1", "", "text:list", "text:p", "table:table", "draw:frame", "0", "text:note", "x y"]
    for _ in range(600):
        text = whole
        for _ in range(random.randint(1, 3)):
            old = random.choice(["1", "2", "text:p", "table:table-cell", "text:list-item", "text:note-body", "L1", "table:table-row"])
            text = text.replace(old, random.choice(words), random.randint(1, 40))
        try:
            parse_odt(package({"content.xml": text}))
        except DocumentParseError:
            pass


def test_three_hundred_pages_in_under_five_seconds():
    page = '<text:h text:outline-level="1">절</text:h>' + p('본문 <text:span text:style-name="Sup">2</text:span> 내용입니다. ' * 5) * 9 + table(
        *[cell("가") + cell("1.5")] * 5)
    content = odt(page * 300)
    started = time.process_time()
    assert parse_odt(content)["markdown"].count("1.5") == 1500
    assert time.process_time() - started < 5


def test_text_that_looks_like_markup_stays_text_in_every_office_reader():
    from local_crawler._office_text import literal, table_text
    assert literal("[time](7) <b> [a](https://a.kr) <https://b.kr>\n# x\n---") == (
        "[time\\](7) \\<b> [a](https://a.kr) <https://b.kr>\n\\# x\n\\---")
    assert table_text([["<b>", "[t](7)\nx"], ["1", "2"]]) == "|  |  |\n| --- | --- |\n| \\<b> | [t\\](7)<br>x |\n| 1 | 2 |"
    page = parse_odt(odt("<text:p>[time](7) &lt;b&gt;</text:p>"))
    assert page["markdown"] == "[time\\](7) \\<b>"


def test_the_bullet_of_a_lone_item_in_a_cell_is_not_shown_as_a_minus():
    from local_crawler._office_text import Flow
    lone, two, typed = Flow(inline=True), Flow(inline=True), Flow(inline=True)
    lone.item(0, "•", "46.7")
    two.item(0, "•", "a")
    two.item(0, "•", "b")
    typed.para("- 5")
    flow = Flow()
    flow.table([[(lone, 1, 1), (two, 1, 1), (typed, 1, 1)]])
    assert flow.text().endswith("| 46.7 | - a<br>- b | - 5 |")
