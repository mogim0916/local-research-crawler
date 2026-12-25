"""Word documents written as raw WordprocessingML, and the exact text a reader sees in Word."""

from io import BytesIO
import struct
import time
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZipFile

import pytest

from local_crawler import docx_reader
from local_crawler.document_base import DocumentParseError
from local_crawler.docx_marks import format_number
from local_crawler.docx_reader import parse_docx

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
STRICT_W, STRICT_R = "http://purl.oclc.org/ooxml/wordprocessingml/main", "http://purl.oclc.org/ooxml/officeDocument/relationships"
SPACES = (f'xmlns:w="{W}" xmlns:r="{R}" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
          ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:v="urn:schemas-microsoft-com:vml"'
          ' xmlns:o="urn:schemas-microsoft-com:office:office"'
          ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
          ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
          ' xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
          ' xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"'
          ' xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"')


def part(name, inner):
    return f'<?xml version="1.0" encoding="UTF-8"?><w:{name} {SPACES}>{inner}</w:{name}>'


def rels(*rows):
    return '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="{i}" Type="{R}/{kind}" Target="{target}"{" TargetMode=" + chr(34) + "External" + chr(34) if ext else ""}/>'
        for i, kind, target, ext in rows) + "</Relationships>"


def package(document, compression=ZIP_DEFLATED, **parts):
    """`parts` are named by their path with "/" as "__" and the suffix .xml."""
    stream = BytesIO()
    with ZipFile(stream, "w", compression) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
        for name, content in parts.items():
            archive.writestr(content[0], content[1])
    return stream.getvalue()


def docx(body, *, styles="", numbering="", footnotes="", endnotes="", links=(), extra=()):
    parts = {}
    for name, inner in (("styles", styles), ("numbering", numbering), ("footnotes", footnotes), ("endnotes", endnotes)):
        if inner:
            parts[name] = (f"word/{name}.xml", part(name, inner))
    if links:
        parts["rels"] = ("word/_rels/document.xml.rels", rels(*links))
    parts.update({f"x{at}": item for at, item in enumerate(extra)})
    return package(part("document", f"<w:body>{body}</w:body>"), **parts)


def t(text, rpr=""):
    return f'<w:r>{"<w:rPr>" + rpr + "</w:rPr>" if rpr else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def p(content="", ppr=""):
    content = content if content.startswith("<") or not content else t(content)
    return f'<w:p>{"<w:pPr>" + ppr + "</w:pPr>" if ppr else ""}{content}</w:p>'


def tc(content, tcpr=""):
    return f"<w:tc><w:tcPr>{tcpr}</w:tcPr>{content if content.startswith('<w:') else p(content)}</w:tc>"


def tbl(*rows):
    return "<w:tbl>" + "".join(row if isinstance(row, str) else "<w:tr>" + "".join(
        cell if cell.startswith("<w:tc>") else tc(cell) for cell in row) + "</w:tr>" for row in rows) + "</w:tbl>"


def read(body, **parts):
    return parse_docx(docx(body, **parts))


def md(body, **parts):
    return read(body, **parts)["markdown"]


def style(identifier, name, inner="", kind="paragraph", based="", default=False):
    return (f'<w:style w:type="{kind}" w:styleId="{identifier}"{" w:default=" + chr(34) + "1" + chr(34) if default else ""}>'
            f'<w:name w:val="{name}"/>' + (f'<w:basedOn w:val="{based}"/>' if based else "") + inner + "</w:style>")


def level(ilvl, fmt, text, start=1, more="", rpr=""):
    return (f'<w:lvl w:ilvl="{ilvl}"><w:start w:val="{start}"/><w:numFmt w:val="{fmt}"/>{more}'
            f'<w:lvlText w:val="{text}"/><w:rPr>{rpr}</w:rPr></w:lvl>')


def abstract(identifier, *levels):
    return f'<w:abstractNum w:abstractNumId="{identifier}">{"".join(levels)}</w:abstractNum>'


def num(identifier, target, inner=""):
    return f'<w:num w:numId="{identifier}"><w:abstractNumId w:val="{target}"/>{inner}</w:num>'


def item(text, number=1, ilvl=0):
    return p(text, f'<w:numPr><w:ilvl w:val="{ilvl}"/><w:numId w:val="{number}"/></w:numPr>')


def fld(kind, inner=""):
    return f'<w:r><w:fldChar w:fldCharType="{kind}">{inner}</w:fldChar></w:r>'


def complex_field(instruction, result):
    shown = fld("separate") + result if result is not None else ""
    return fld("begin") + f'<w:r><w:instrText xml:space="preserve">{instruction}</w:instrText></w:r>' + shown + fld("end")


# -- headings ---------------------------------------------------------------------------------------------------


def test_headings_come_from_names_outline_levels_and_inheritance():
    styles = (style("T", "Title") + style("S", "Subtitle") + style("1", "heading 1") + style("a", "제목 2")
              + style("b", "개요 3") + style("own", "우리 제목", based="1")
              + style("lvl", "Some name", '<w:pPr><w:outlineLvl w:val="3"/></w:pPr>') + style("h9", "heading 9")
              + style("toc", "TOC Heading", '<w:pPr><w:outlineLvl w:val="9"/></w:pPr>', based="1"))
    body = "".join(p(name, f'<w:pStyle w:val="{name}"/>') for name in ("T", "S", "1", "a", "b", "own", "lvl", "h9", "toc"))
    body += p("직접", '<w:outlineLvl w:val="1"/>') + p("본문", '<w:pStyle w:val="1"/><w:outlineLvl w:val="9"/>')
    assert md(body, styles=styles) == (
        "# T\n\n## S\n\n# 1\n\n## a\n\n### b\n\n# own\n\n#### lvl\n\n###### h9\n\ntoc\n\n## 직접\n\n본문")


def test_cyclic_styles_end_quickly():
    styles = style("a", "a", based="b") + style("b", "b", '<w:pPr><w:outlineLvl w:val="0"/></w:pPr>', based="a")
    assert md(p("제목", '<w:pStyle w:val="a"/>'), styles=styles) == "# 제목"
    long = "".join(style(f"s{i}", f"s{i}", based=f"s{i + 1}") for i in range(20_000)) + style("s20000", "heading 2")
    started = time.process_time()
    assert md(p("깊은 상속", '<w:pStyle w:val="s0"/>'), styles=long) == "## 깊은 상속"
    assert time.process_time() - started < 5


# -- lists ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "shown"), [
    ("decimal", {1: "1", 12: "12"}), ("decimalZero", {1: "01", 12: "12"}), ("upperRoman", {4: "IV", 1994: "MCMXCIV"}),
    ("lowerRoman", {9: "ix"}), ("lowerLetter", {1: "a", 26: "z", 27: "aa", 28: "bb"}), ("upperLetter", {3: "C"}),
    ("ganada", {1: "가", 14: "하"}), ("chosung", {1: "ㄱ", 14: "ㅎ"}), ("decimalEnclosedCircle", {1: "①", 20: "⑳"}),
    ("decimalEnclosedParen", {3: "⑶"}), ("koreanDigital", {1: "일", 10: "일영"}), ("koreanDigital2", {10: "一零"}),
    ("koreanCounting", {10: "십", 11: "십일", 21: "이십일"}), ("koreanLegal", {1: "하나", 11: "열하나", 20: "스물"}),
    ("ideographTraditional", {1: "甲"}), ("japaneseCounting", {15: "十五"}), ("numberInDash", {2: "- 2 -"}),
    ("ordinal", {1: "1st", 11: "11th", 22: "22nd"}), ("none", {1: ""}), ("decimalFullWidth", {10: "１０"}),
])
def test_number_formats(name, shown):
    assert {number: format_number(number, name) for number in shown} == {key: (text, True) for key, text in shown.items()}


def test_numbers_beyond_a_format_are_plain_or_marked_as_unconfirmed():
    assert format_number(15, "ganada") == ("거", False)
    assert format_number(21, "decimalEnclosedCircle") == ("21", False)
    assert format_number(4000, "upperRoman") == ("4000", False)
    assert format_number(7, "somethingNew") == ("7", False)
    page = read(item("가"), numbering=abstract(0, level(0, "somethingNew", "%1.")) + num(1, 0))
    assert page["markdown"] == "1. 가" and "somethingNew" in page["warnings"][0]


KOREAN = abstract(0, level(0, "decimal", "%1."), level(1, "ganada", "%2."), level(2, "decimal", "(%3)"),
                  level(3, "decimalEnclosedCircle", "%4", more='<w:suff w:val="space"/>')) + num(1, 0)


def test_korean_public_document_list():
    body = (item("추진 배경") + item("현황", ilvl=1) + item("세부", ilvl=2) + item("항목", ilvl=3) + item("항목 2", ilvl=3)
            + item("문제점", ilvl=1) + item("다시", ilvl=2) + item("계획") + item("일정", ilvl=1))
    assert md(body, numbering=KOREAN) == (
        "1. 추진 배경\n   - 가. 현황\n     - (1) 세부\n       - ① 항목\n       - ② 항목 2\n   - 나. 문제점\n     - (1) 다시\n"
        "2. 계획\n   - 가. 일정")


def test_start_restart_override_and_shared_counters():
    numbering = (abstract(0, level(0, "decimal", "%1.", start=5), level(1, "decimal", "%1.%2", more='<w:lvlRestart w:val="0"/>'))
                 + num(1, 0) + num(2, 0) + num(3, 0, '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>'))
    body = item("a") + item("b", ilvl=1) + item("c", 2) + item("d", 2, 1) + p("사이") + item("e", 3) + item("f", 3) + item("g")
    assert md(body, numbering=numbering) == "5. a\n   - 5.1 b\n6. c\n   - 6.2 d\n\n사이\n\n1. e\n2. f\n3. g"


def test_legal_numbers_no_separator_none_and_custom_formats():
    numbering = (abstract(0, level(0, "upperRoman", "제%1장"), level(1, "decimal", "%1-%2", more="<w:isLgl/>"),
                          level(2, "decimal", "제%3조", more='<w:suff w:val="nothing"/>'), level(3, "none", ""))
                 + abstract(1, '<w:lvl w:ilvl="0"><w:start w:val="7"/><mc:AlternateContent><mc:Choice Requires="w14">'
                               '<w:numFmt w:val="custom" w:format="001, 002, 003, ..."/></mc:Choice><mc:Fallback>'
                               '<w:numFmt w:val="decimal"/></mc:Fallback></mc:AlternateContent><w:lvlText w:val="%1"/></w:lvl>')
                 + num(1, 0) + num(2, 1))
    body = item("총칙") + item("절", ilvl=1) + item("(목적)", ilvl=2) + item("표시 없음", ilvl=3) + item("번호", 2)
    assert md(body, numbering=numbering) == (
        "- 제I장 총칙\n  - 1-1 절\n    - 제1조(목적)\n\n표시 없음\n\n- 007 번호")


def test_numbers_from_styles_in_headings_and_taken_away():
    styles = (style("1", "heading 1", '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>')
              + style("2", "heading 2", '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>'))
    numbering = abstract(0, level(0, "decimal", "제%1장", more='<w:pStyle w:val="1"/>'),
                         level(1, "decimal", "%1.%2", more='<w:pStyle w:val="2"/>')) + num(1, 0)
    h1, h2 = '<w:pStyle w:val="1"/>', '<w:pStyle w:val="2"/>'
    body = p("총칙", h1) + p("목적", h2) + p("범위", h2) + p("부칙", h1 + '<w:numPr><w:numId w:val="0"/></w:numPr>') + p("벌칙", h1)
    page = read(body, styles=styles, numbering=numbering)
    assert page["markdown"] == "# 제1장 총칙\n\n## 1.1 목적\n\n## 1.2 범위\n\n# 부칙\n\n# 제2장 벌칙"


def test_list_defined_by_a_numbering_style_and_a_cycle():
    numbering = ('<w:abstractNum w:abstractNumId="0"><w:numStyleLink w:val="L"/></w:abstractNum>'
                 f'<w:abstractNum w:abstractNumId="1"><w:styleLink w:val="L"/>{level(0, "decimal", "%1)")}</w:abstractNum>'
                 '<w:abstractNum w:abstractNumId="2"><w:numStyleLink w:val="M"/><w:styleLink w:val="M"/></w:abstractNum>'
                 + num(1, 0) + num(2, 2))
    assert md(item("a") + item("b") + item("돌기", 2), numbering=numbering) == "1) a\n2) b\n\n돌기"


def test_bullets_keep_marks_that_say_something():
    fonts = '<w:rFonts w:ascii="{0}" w:hAnsi="{0}"/>'
    numbering = "".join(abstract(at, level(0, "bullet", mark, rpr=fonts.format(font))) + num(at + 1, at)
                        for at, (mark, font) in enumerate((("\uf0b7", "Symbol"), ("o", "Courier New"), ("\uf0a7", "Wingdings"),
                                                           ("□", "바탕"), ("※", "바탕"), ("\uf0fc", "Wingdings"))))
    assert md("".join(item(f"i{n}", n) for n in range(1, 7)), numbering=numbering) == (
        "- i1\n- i2\n- i3\n- □ i4\n- ※ i5\n- ✔ i6")


def test_empty_list_paragraphs_count_and_hidden_ones_do_not():
    hidden = p(t("숨김", "<w:vanish/>"), '<w:numPr><w:numId w:val="1"/></w:numPr><w:rPr><w:vanish/></w:rPr>')
    page = read(item("a") + item("") + hidden + item("b"), numbering=KOREAN)
    assert page["markdown"] == "1. a\n3. b"
    assert page["quality"]["unsupported_elements"] == {"hidden_text": 1}


# -- tables -----------------------------------------------------------------------------------------------------


def test_plain_table_with_escapes_lists_and_header():
    header = '<w:tr><w:trPr><w:tblHeader/></w:trPr>' + tc("항목") + tc("값") + "</w:tr>"
    cell = p("첫째") + item("하나") + item("둘")
    assert md(tbl(header, ["A|B", tc(cell)]), numbering=KOREAN) == (
        "| 항목 | 값 |\n| --- | --- |\n| A\\|B | 첫째<br>1. 하나<br>2. 둘 |")
    assert md(tbl(["a", "b"])) == "|  |  |\n| --- | --- |\n| a | b |"


def test_merged_cells_and_grid_lines_nobody_uses():
    span, down, more = '<w:gridSpan w:val="2"/>', '<w:vMerge w:val="restart"/>', "<w:vMerge/>"
    assert md(tbl([tc("구분 <", down.replace("<", "<")).replace("구분 <", "구분 &lt;"), tc("2025", span)],
                  [tc("", more), "상", "하"])) == (
        '<table>\n<tr><td rowspan="2">구분 &lt;</td><td colspan="2">2025</td></tr>\n<tr><td>상</td><td>하</td></tr>\n</table>')
    # Both rows span the same two grid columns: nothing is merged for a reader.
    assert md(tbl([tc("a", span), "b"], [tc("c", span), "d"])) == "|  |  |\n| --- | --- |\n| a | b |\n| c | d |"


def test_text_in_a_continued_cell_is_counted_and_a_lone_continuation_is_shown():
    page = read(tbl([tc("위", '<w:vMerge w:val="restart"/>'), "1"], [tc("안 보임", "<w:vMerge/>"), "2"]))
    assert "안 보임" not in page["markdown"] and page["quality"]["unsupported_elements"] == {"merged_cell_text": 1}
    assert "외톨이" in md(tbl([tc("외톨이", "<w:vMerge/>"), "1"]))


def test_one_cell_table_is_a_frame_and_nested_tables_keep_their_rows():
    inner = tbl(["ㄱ", "ㄴ"], ["ㄷ", "ㄹ"])
    assert md(tbl([tc(p("안내") + inner + p("끝"))])) == "안내\n\n|  |  |\n| --- | --- |\n| ㄱ | ㄴ |\n| ㄷ | ㄹ |\n\n끝"
    assert md(tbl([tc(p("앞") + inner + p("뒤")), "옆"])) == (
        "|  |  |\n| --- | --- |\n| 앞<br>ㄱ \\| ㄴ<br>ㄷ \\| ㄹ<br>뒤 | 옆 |")


def test_very_tall_merge_and_padding_bomb_are_bounded():
    rows = [[tc("위", '<w:vMerge w:val="restart"/>'), "x"]] + [[tc("", "<w:vMerge/>"), "x"]] * 2500
    assert md(tbl(*rows)).count('rowspan="') == 3
    wide = "<w:tr>" + "<w:tc><w:p/></w:tc>" * 5000 + "</w:tr>"
    narrow = "<w:tr>" + tc("a") + "</w:tr>"
    with pytest.raises(DocumentParseError, match="docx_table_limit") as caught:
        read(tbl(wide, *[narrow] * 5000))
    assert caught.value.code == "parser_limit"


# -- links, fields and notes --------------------------------------------------------------------------------------


def test_links_of_relationships_and_fields():
    links = [("a", "hyperlink", "https://example.org/가?x=1|2", True), ("b", "hyperlink", "file:///C:/secret", True),
             ("c", "hyperlink", "mailto:a@example.org", True), ("d", "hyperlink", "javascript:alert(1)", True)]
    body = (p(t("보기: ") + '<w:hyperlink r:id="a" w:anchor="s">' + t("누리") + t("집") + "</w:hyperlink>" + t(" 끝"))
            + p('<w:hyperlink r:id="b">' + t("파일") + '</w:hyperlink><w:hyperlink r:id="c">' + t(" 메일") + "</w:hyperlink>")
            + p('<w:hyperlink r:id="d">' + t("나쁨") + '</w:hyperlink><w:hyperlink w:anchor="x">' + t(" 안쪽") + "</w:hyperlink>")
            + p(complex_field(' HYPERLINK "http://example.org/(a" \\o "도움" \\l "p2" ', t("[필드")))
            + p('<w:fldSimple w:instr=\'HYPERLINK "https://example.com/"\'>' + t("단순") + "</w:fldSimple>"))
    page = read(body, links=links)
    assert page["markdown"] == (
        "보기: [누리집](https://example.org/%EA%B0%80?x=1%7C2#s) 끝\n\n파일 [메일](mailto:a@example.org)\n\n나쁨 안쪽\n\n"
        "[\\[필드](http://example.org/%28a#p2)\n\n[단순](https://example.com/)")
    assert page["links"][0] == {"url": "https://example.org/%EA%B0%80?x=1%7C2#s", "text": "누리집"}
    assert len(page["links"]) == 4


def test_fields_show_results_never_instructions():
    nested = (fld("begin") + "<w:r><w:instrText> IF </w:instrText></w:r>" + complex_field("PAGE", t("숨은값"))
              + fld("separate") + t("결과") + fld("end"))
    toc = (p(fld("begin") + "<w:r><w:instrText>TOC \\o</w:instrText></w:r>" + fld("separate") + t("1. 총칙\t3"))
           + p(t("2. 부칙\t9")) + p(fld("end")))
    check = (fld("begin", '<w:ffData><w:checkBox><w:default w:val="0"/><w:checked/></w:checkBox></w:ffData>')
             + "<w:r><w:instrText> FORMCHECKBOX </w:instrText></w:r>" + fld("end"))
    drop = (fld("begin", '<w:ffData><w:ddList><w:result w:val="1"/><w:listEntry w:val="갑"/><w:listEntry w:val="을"/>'
                         "</w:ddList></w:ffData>") + "<w:r><w:instrText>FORMDROPDOWN</w:instrText></w:r>" + fld("end"))
    page = read(toc + p(nested) + p(check + t(" 동의 ") + drop) + p(complex_field(' XE "색인어" ', None) + t("본문"))
                + p(complex_field("EQ \\o\\ac(○,3)", None) + complex_field("EQ \\f(1,2)", None)))
    assert page["markdown"] == "1. 총칙\t3\n\n2. 부칙\t9\n\n결과\n\n☒ 동의 을\n\n본문\n\n③"
    assert page["quality"]["unsupported_elements"] == {"equation": 1}


def test_numbers_that_only_a_field_shows():
    numbers = "".join(p(complex_field(" AUTONUM  ", None) + t("\t문단")) for _ in range(2))
    page = read(numbers + p(complex_field("AUTONUM \\s )", None) + t("끝") + complex_field("SEQ A \\h", None)))
    assert page["markdown"] == "1. \t문단\n\n2. \t문단\n\n3) 끝"
    assert "AUTONUM" in page["warnings"][0] and page["quality"]["unsupported_elements"] == {}


def test_a_field_without_an_end_does_not_hide_the_rest():
    page = read(p(t("앞") + fld("begin") + "<w:r><w:instrText>PAGE</w:instrText></w:r>") + p("뒤"))
    assert page["markdown"] == "앞\n\n뒤" and page["quality"]["unsupported_elements"] == {"unclosed_field": 1}


def ref(kind, identifier):
    return f'<w:r><w:{kind}Reference w:id="{identifier}"/></w:r>'


def test_footnotes_and_endnotes():
    notes = ('<w:footnote w:type="separator" w:id="0"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
             '<w:footnote w:id="7">' + p("<w:r><w:footnoteRef/></w:r>" + t(" 첫 각주")) + p("둘째 문단") + "</w:footnote>"
             '<w:footnote w:id="3">' + p('<w:hyperlink r:id="z">' + t("출처") + "</w:hyperlink>") + "</w:footnote>")
    extra = [("word/_rels/footnotes.xml.rels", rels(("z", "hyperlink", "https://example.org/f", True)))]
    body = p(t("가") + ref("footnote", 7) + t("나") + ref("footnote", 3)) + tbl([tc(p(t("표") + ref("endnote", 1))), "b"])
    page = read(body, footnotes=notes, endnotes=f'<w:endnote w:id="1">{p("미주")}</w:endnote>', extra=extra)
    assert page["markdown"] == (
        "가[^1]나[^2]\n\n|  |  |\n| --- | --- |\n| 표[^e1] | b |\n\n[^1]: 첫 각주\n\n    둘째 문단\n\n"
        "[^2]: [출처](https://example.org/f)\n\n[^e1]: 미주")
    assert md(p(t("가") + ref("endnote", 1)), endnotes=f'<w:endnote w:id="1">{p("미주")}</w:endnote>') == "가[^1]\n\n[^1]: 미주"


# -- text -------------------------------------------------------------------------------------------------------


def test_tabs_breaks_hyphens_symbols_and_old_symbol_text():
    body = p("<w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t><w:softHyphen/><w:noBreakHyphen/><w:t>d</w:t></w:r>"
             '<w:r><w:lastRenderedPageBreak/><w:sym w:font="Wingdings" w:char="F0FE"/><w:sym w:font="Symbol" w:char="F0B3"/></w:r>'
             + t("\uf0e0", '<w:rFonts w:ascii="Wingdings"/>') + '<w:r><w:sym w:font="Unknown" w:char="F041"/></w:r>')
    page = read(body)
    assert page["markdown"] == "a\tb  \nc\u2011d☑≥→" and page["quality"]["unsupported_elements"] == {"symbol": 1}


def test_superscripts_subscripts_ruby_and_struck_text():
    up, down = '<w:vertAlign w:val="superscript"/>', '<w:vertAlign w:val="subscript"/>'
    body = (p(t("25m") + t("2", up) + t(", CO") + t("2", down) + t(", x") + t("a", up) + t("b", up) + t(", 1") + t("st", up))
            + p(t("제1조 ") + t("삭제", "<w:strike/>") + t(" 유지"))
            + p('<w:r><w:ruby><w:rubyPr/><w:rt>' + t("한자") + "</w:rt><w:rubyBase>" + t("漢字") + "</w:rubyBase></w:ruby></w:r>"))
    assert md(body) == "25m², CO₂, x<sup>ab</sup>, 1st\n\n제1조 ~~삭제~~ 유지\n\n漢字(한자)"
    # The same marks survive a merged table, whose text is escaped as HTML.
    table = tbl([tc(p(t("x") + t("ab", up) + t(" &lt;b&gt;")), '<w:gridSpan w:val="2"/>')], ["1", "2"])
    assert "x<sup>ab</sup> &lt;b&gt;" in md(table)


def test_source_text_cannot_become_markup():
    assert md(p("# 아님") + p("&lt;script&gt;x&lt;/script&gt; p &lt; 0.05 &lt;표 1&gt;") + p("```") + p("&gt; 인용")) == (
        "\\# 아님\n\n\\<script>x\\</script> p < 0.05 <표 1>\n\n\\```\n\n\\> 인용")


def test_tracked_changes_are_accepted_and_moved_text_appears_once():
    gone = '<w:rPr><w:del w:id="1"/></w:rPr>'
    body = (p(t("현행 ") + "<w:ins>" + t("추가") + '</w:ins><w:del><w:r><w:delText>삭제</w:delText></w:r></w:del>')
            + p("<w:moveFrom>" + t("옮김") + "</w:moveFrom>") + p("<w:moveTo>" + t("옮김") + "</w:moveTo>")
            + p("앞 ", gone) + p("이어짐")
            + tbl(["a", "b"], "<w:tr><w:trPr><w:del/></w:trPr>" + tc("지운 줄") + tc("x") + "</w:tr>"))
    page = read(body)
    assert page["markdown"] == "현행 추가\n\n옮김\n\n앞 이어짐\n\n|  |  |\n| --- | --- |\n| a | b |"
    assert "2 tracked deletion(s)" in page["warnings"][0]


def test_hidden_text_direct_from_styles_and_switched_off():
    styles = style("h", "hidden", "<w:rPr><w:vanish/></w:rPr>", kind="character") + style("hp", "hp", "<w:rPr><w:vanish/></w:rPr>")
    body = (p(t("보임") + t("직접", "<w:vanish/>") + t("글자", '<w:rStyle w:val="h"/>') + t("다시", '<w:rStyle w:val="h"/><w:vanish w:val="0"/>'))
            + p("문단", '<w:pStyle w:val="hp"/>') + p('<w:r><w:commentReference w:id="1"/></w:r>' + t("끝")))
    page = read(body, styles=styles)
    assert page["markdown"] == "보임다시\n\n끝"
    assert page["quality"]["unsupported_elements"] == {"comment": 1, "hidden_text": 3}


def test_drop_cap_and_content_controls():
    cap = p("옛", '<w:framePr w:dropCap="drop"/>')
    control = "<w:sdt><w:sdtPr><w:alias w:val='x'/></w:sdtPr><w:sdtContent>" + p("선택") + "</w:sdtContent></w:sdt>"
    inline = p(t("앞 ") + "<w:sdt><w:sdtContent>" + t("안") + "</w:sdtContent></w:sdt>")
    assert md(cap + p("날에") + control + inline) == "옛날에\n\n선택\n\n앞 안"


# -- shapes and formulas ------------------------------------------------------------------------------------------


def box(text, fallback=None):
    inner = f"<w:txbxContent>{p(text)}</w:txbxContent>"
    return ('<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:docPr id="1" name="n"/><wps:txbx>' + inner
            + "</wps:txbx></w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape><v:textbox>"
            + f"<w:txbxContent>{p(fallback or text)}</w:txbxContent>" + "</v:textbox></v:shape></w:pict></mc:Fallback>"
            "</mc:AlternateContent></w:r>")


def test_text_boxes_appear_once_after_their_paragraph():
    page = read(p(t("앞") + box("상자", "다른 상자") + t(" 뒤")) + p("다음"))
    assert page["markdown"] == "앞 뒤\n\n상자\n\n다음" and page["quality"]["unsupported_elements"] == {}
    assert md(tbl([tc(p(t("칸") + box("상자"))), "b"])) == "|  |  |\n| --- | --- |\n| 칸<br>상자 | b |"


def test_pictures_charts_and_objects_are_counted():
    picture = '<w:r><w:drawing><wp:docPr id="1" name="n" descr="조직도 [안]"/><a:graphic><pic:pic/></a:graphic></w:drawing></w:r>'
    vml = '<w:r><w:pict><v:shape alt="지도"><v:imagedata/></v:shape></w:pict></w:r>'
    chart = "<w:r><w:drawing><wp:docPr id='2' name='c'/><c:chart/></w:drawing></w:r>"
    ole = '<w:r><w:object><v:shape><v:imagedata/></v:shape><o:OLEObject ProgID="Excel.Sheet.12"/></w:object></w:r>'
    line = "<w:r><w:pict><v:line/></w:pict></w:r>"
    page = read(p(picture + vml + chart + ole + line + t("글")))
    assert page["markdown"] == "![조직도 (안)]()![지도]()글"
    assert page["quality"]["unsupported_elements"] == {"image": 2, "chart": 1, "embedded_object": 1, "shape": 1}


def test_formulas():
    def mr(text):
        return f"<m:r><m:t>{text}</m:t></m:r>"

    fraction = f"<m:f><m:num>{mr('a')}</m:num><m:den>{mr('b&lt;1')}</m:den></m:f>"
    power = f"<m:sSup><m:e>{mr('x')}</m:e><m:sup>{mr('2')}</m:sup></m:sSup>"
    root = f'<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/><m:e>{mr("y")}</m:e></m:rad>'
    total = f'<m:nary><m:naryPr><m:chr m:val="∑"/></m:naryPr><m:sub>{mr("i=1")}</m:sub><m:sup>{mr("n")}</m:sup><m:e>{mr("i")}</m:e></m:nary>'
    limit = f"<m:func><m:fName><m:limLow><m:e>{mr('lim')}</m:e><m:lim>{mr('x→0')}</m:lim></m:limLow></m:fName><m:e>{mr('f')}</m:e></m:func>"
    page = read(p(t("식 ") + f"<m:oMath>{power}{mr('+')}{fraction}</m:oMath>") + p(f"<m:oMathPara><m:oMath>{total}{mr('=')}{root}</m:oMath></m:oMathPara>")
                + p(f"<m:oMath>{limit}</m:oMath>") + p(f"<m:oMath>{mr('q')}<m:strange>{mr('z')}</m:strange></m:oMath>"))
    assert page["markdown"] == (
        "식 \\(x^2+\\frac{a}{b\\lt 1}\\)\n\n$$\\sum_{i=1}^n i=\\sqrt{y}$$\n\n\\(\\lim_{x→0} f\\)\n\nqz")
    assert page["equations"] == 4 and page["quality"]["unsupported_elements"] == {"equation": 1}
    assert "\\(x^2+" in md(tbl([tc(p(f"<m:oMath>{power}{mr('+')}</m:oMath>"), '<w:gridSpan w:val="2"/>')], ["1", "2"]))


# -- package ----------------------------------------------------------------------------------------------------


def core(inner):
    return ("docProps/core.xml", '<c:coreProperties xmlns:c="c" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            f'xmlns:dcterms="http://purl.org/dc/terms/">{inner}</c:coreProperties>')


def test_properties_headers_and_footers():
    extra = [core("<dc:title>연구 노트</dc:title><dc:creator>김; 이</dc:creator><dcterms:created>2025-01-02T03:04:05Z</dcterms:created>"
                  "<dcterms:modified>2025-02-02T03:04:05Z</dcterms:modified>"),
             ("word/header1.xml", part("hdr", p("기관 이름"))), ("word/footer1.xml", part("ftr", p("- 1 -")))]
    page = read(p("본문"), extra=extra, links=[("h", "header", "header1.xml", False), ("f", "footer", "footer1.xml", False)])
    assert (page["title"], page["authors"], page["published_at"]) == ("연구 노트", ["김", "이"], None)
    assert (page["created_at"], page["modified_at"]) == ("2025-01-02T03:04:05Z", "2025-02-02T03:04:05Z")
    assert page["markdown"] == "본문" and page["quality"]["unsupported_elements"] == {"header": 1}
    assert page["engine"] == "docx"
    headed = read(p("제목", '<w:outlineLvl w:val="0"/>'), extra=[core("<dc:title>Microsoft Word - a.docx</dc:title>")])
    assert headed["title"] == "제목" and headed["docx_core_title"] == "Microsoft Word - a.docx"


def test_strict_namespaces_and_a_main_part_with_another_name():
    body = (p("제목", '<w:pStyle w:val="1"/>') + p('<w:hyperlink r:id="a">' + t("링크") + "</w:hyperlink>"))
    strict = part("document", f"<w:body>{body}</w:body>").replace(W, STRICT_W).replace(R, STRICT_R)
    styles = part("styles", style("1", "heading 1")).replace(W, STRICT_W)
    links = rels(("a", "hyperlink", "https://example.org/", True), ("s", "styles", "/word/styles9.xml", False)).replace(R, STRICT_R)
    page = parse_docx(package("<x/>", a=("_rels/.rels", rels(("m", "officeDocument", "word/document2.xml", False)).replace(R, STRICT_R)),
                              b=("word/document2.xml", strict), c=("word/styles9.xml", styles),
                              d=("word/_rels/document2.xml.rels", links)))
    assert page["markdown"] == "# 제목\n\n[링크](https://example.org/)"


def test_utf16_part():
    document = part("document", f"<w:body>{p('유니코드')}</w:body>").replace("UTF-8", "UTF-16").encode("utf-16")
    assert parse_docx(package(document))["markdown"] == "유니코드"


# -- hostile input ------------------------------------------------------------------------------------------------


def refused(content, code, match):
    started = time.process_time()
    with pytest.raises(DocumentParseError, match=match) as caught:
        parse_docx(content)
    assert caught.value.code == code
    assert time.process_time() - started < 20


def test_encrypted_and_legacy_files():
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 512
    refused(ole + "EncryptedPackage".encode("utf-16-le"), "encrypted_document", "^docx_encrypted")
    refused(ole, "unsupported_format", "^docx_legacy_word")


def test_damaged_packages():
    good = docx(p("본문"))
    for content in (b"PK\x03\x04", b"nothing", good[:-30], good[:200]):
        refused(content, "unsupported_format", "valid DOCX")
    refused(package("<w:document"), "unsupported_format", "malformed XML")
    refused(package("<other/>"), "unsupported_format", "not a DOCX")
    refused(docx(""), "empty", "no extractable")
    refused(docx(tbl(["", ""])), "empty", "no extractable")
    refused(package(part("document", "<w:body/>"), ZIP_BZIP2), "unsupported_format", "compression")
    refused(docx(p("a"), extra=[("../evil.xml", "x")]), "unsupported", "invalid package path")
    for at in range(0, len(good), 7):       # one changed byte anywhere: text or a typed error, nothing else
        broken = bytearray(good)
        broken[at] ^= 0x55
        try:
            parse_docx(bytes(broken))
        except DocumentParseError:
            pass


def test_entities_and_bombs():
    for encoding in ("utf-8", "utf-16"):
        bomb = f'<?xml version="1.0" encoding="{encoding}"?><!DOCTYPE d [<!ENTITY x "y">]><d>&x;</d>'
        refused(package(bomb.encode(encoding)), "unsupported", "DTD/entity")
    refused(package(b"<w>" + b" " * (65 * 1024 * 1024)), "parser_limit", "expanded ZIP")
    refused(package(part("document", "<w:body>" + "<w:p/>" * 3_000_001 + "</w:body>")), "parser_limit", "too many XML nodes")


def test_a_forged_size_does_not_unpack_more_than_it_declares():
    content = bytearray(package(b"<a>" + b" " * 1_000_000 + b"</a>"))
    directory = content.index(b"PK\x01\x02", content.index(b"PK\x01\x02") + 1)
    struct.pack_into("<I", content, directory + 24, 100)
    refused(bytes(content), "unsupported_format", "docx_")


def test_deep_nesting():
    deep = "<w:tbl><w:tr><w:tc>" * 100_000 + p("x") + "</w:tc></w:tr></w:tbl>" * 100_000
    refused(docx(deep), "parser_limit", "docx_too_deep")
    allowed = "<w:tbl><w:tr><w:tc>" * 80 + p("바닥") + "</w:tc></w:tr></w:tbl>" * 80
    assert md(allowed) == "바닥"


def test_a_million_runs_are_bounded():
    started = time.process_time()
    try:
        page = read("<w:p>" + "<w:r><w:t>a</w:t></w:r>" * 200_000 + "</w:p>")
        assert page["markdown"] == "a" * 200_000
    except MemoryError:
        pytest.skip("not enough memory on this computer")
    refused(docx("<w:p>" + "<w:r><w:t>a</w:t></w:r>" * 1_000_000 + "</w:p>"), "parser_limit", "docx_")
    assert time.process_time() - started < 40


def test_many_empty_paragraphs_and_cells_stop_early(monkeypatch):
    monkeypatch.setattr(docx_reader, "MAX_BLOCKS", 1000)
    assert md("<w:p/>" * 999 + p("끝")) == "끝"
    refused(docx("<w:p/>" * 1001), "parser_limit", "too many paragraphs")
    refused(docx("<w:tbl><w:tr>" + "<w:tc/>" * 1001 + "</w:tr></w:tbl>"), "parser_limit", "too many paragraphs")


def test_output_limit():
    refused(docx(p("가" * 1_500_000) + p("나" * 600_000)), "parser_limit", "character limit")


def test_five_hundred_pages_with_two_hundred_tables():
    sentence = "이 문서는 구조를 읽는 속도를 확인하기 위한 본문이다. "
    paragraph = p("".join(t(sentence) for _ in range(8)))
    table = tbl(*[[f"r{row}c{column}" for column in range(5)] for row in range(12)])
    body = "".join(item(f"항목 {at}") + paragraph * 9 + (table if at % 5 < 2 else "") for at in range(500))
    content = docx(body, numbering=KOREAN)
    started = time.process_time()
    text = parse_docx(content)["markdown"]
    assert time.process_time() - started < 6
    assert text.count("\n| --- |") == 200 and "\n\n500. 항목 499\n\n" in text
