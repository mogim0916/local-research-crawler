import random
import time

import pytest

from local_crawler.document_base import DocumentParseError
from local_crawler.rtf import parse_rtf

HEAD = (r"{\rtf1\ansi\ansicpg949\deff0{\fonttbl{\f0\fnil\fcharset129 \'b8\'bc\'c0\'ba;}{\f1\fcharset0 Arial;}"
        r"{\f2\fcharset2 Symbol;}{\f3\fcharset128 MS Gothic;}{\f4\fcharset2 Wingdings;}{\f5\fcharset204 Times;}}"
        r"{\stylesheet{\ql Normal;}{\s1\outlinelevel0 heading 1;}{\s2 \'c1\'a6\'b8\'f1 2;}{\*\cs10 Default;}{\s3 Title;}}"
        r"{\*\generator Test;}")


def korean(text, page="cp949"):
    return "".join(rf"\'{byte:02x}" for byte in text.encode(page))


def rtf(body, head=HEAD):
    return (head + body + "}").encode("latin-1")


def read(body):
    return parse_rtf(rtf(body))["markdown"]


def failure(content):
    with pytest.raises(DocumentParseError) as caught:
        parse_rtf(content)
    return caught.value.code


def test_every_font_has_its_own_code_page_and_unicode_words_replace_their_stand_ins():
    body = (rf"\f0 {korean('예산 1,234원')} \f1 caf\'e9 \f3 {korean('東京', 'cp932')} \f5 {korean('Москва', 'cp1251')}\par"
            r"\uc1\u44032?\u-10179?\u-8704? {\uc2\u8364\'80\'80 5} {\uc0\u8722 3}\par"
            r"\f2 a \'b3 5\f1  \u-4013? \'93q\'94 a\~b\_c \{x\}\par")
    assert read(body).split("\n\n") == ["예산 1,234원 café 東京 Москва", "가😀 € 5 −3", "α ≥ 5 � “q” a\u00a0b-c {x}"]


def test_a_lost_half_of_a_surrogate_pair_does_not_break_the_text():
    assert read(r"a\u-10179?b\par") == "a�b"


def test_headings_come_from_outline_levels_and_from_style_names():
    body = (r"\pard\s3 Report\par\pard\s1 One\par\pard\s2 Two\par\pard\s1\outlinelevel9 body\par"
            r"\pard\outlinelevel2 Three\par\pard # plain\par")
    page = parse_rtf(rtf(body))
    assert page["markdown"] == "# Report\n\n# One\n\n## Two\n\nbody\n\n### Three\n\n\\# plain"
    assert page["title"] == "Report" and page["title_provenance"] == "rtf first heading"


def test_lists_show_the_marks_of_the_file_and_nest():
    body = (r"\pard{\listtext\f1 1.\tab}\ls1 one\par{\listtext\f2\'b7\tab}\ilvl1 dot\line next line\par"
            rf"{{\listtext\f0 {korean('나.')}\tab}}\ilvl1 letter\par{{\listtext 2.\tab}}\ilvl0 two\par"
            r"\pard after\par{\pntext\f4\'a7\tab}old\par\pard\ls2 no mark\par")
    page = parse_rtf(rtf(body))
    assert page["markdown"] == ("1. one\n   - dot  \n     next line\n   - 나. letter\n2. two\n\nafter\n\n- old\n- no mark")
    assert any("no shown number" in warning for warning in page["warnings"])


def test_table_cells_get_their_spans_from_borders_and_merge_marks():
    row = r"\trowd\trleft0{0}\pard\intbl {1}\row"
    body = "".join((
        row.replace("{0}", r"\clvmgf\cellx1000\cellx3000").replace("{1}", r"Item\cell Score\cell"),
        row.replace("{0}", r"\clvmrg\cellx1010\cellx2000\cellx3005").replace("{1}", r"\cell 1,234.50\cell -7%\cell"),
        r"\pard after\par"))
    assert read(body) == ('<table>\n<tr><td rowspan="2">Item</td><td colspan="2">Score</td></tr>\n'
                          "<tr><td>1,234.50</td><td>-7%</td></tr>\n</table>\n\nafter")


def test_a_header_row_a_horizontal_merge_and_two_paragraphs_in_a_cell():
    body = (r"\trowd\trhdr\cellx1\cellx2000\cellx4000\pard\intbl a\cell b|c\cell d\par e\cell\row"
            r"\trowd\cellx1\cellx2000\cellx4000\pard\intbl 1\cell 2\cell 3\cell\row\pard\par")
    assert read(body.replace(r"\cellx1\c", r"\cellx1000\c")) == "| a | b\\|c | d<br>e |\n| --- | --- | --- |\n| 1 | 2 | 3 |"
    merged = r"\trowd\clmgf\cellx1000\clmrg\cellx2000\cellx3000\pard\intbl a\cell\cell b\cell\row"
    assert '<td colspan="2">a</td><td>b</td>' in read(merged)


def test_nested_tables_keep_their_text_in_the_outer_cell():
    body = (r"\trowd\cellx3000\cellx6000\pard\intbl before\par\pard\intbl\itap2 in1\nestcell in2\nestcell"
            r"{\*\nesttableprops\trowd\cellx1000\cellx2000\nestrow}{\nonesttables\par}"
            r"\pard\intbl after\cell right\cell\row\pard end\par")
    assert read(body) == "|  |  |\n| --- | --- |\n| before<br>in1 \\| in2<br>after | right |\n\nend"


def test_footnotes_links_text_boxes_and_raised_digits():
    body = (r"Area 5 m{\super 2}{\super\chftn}{\footnote\pard\plain{\super\chftn} See {\field{\*\fldinst{HYPERLINK "
            r'"https://example.org/a?b=1&c=2"}}{\fldrslt{\ul the law}}}.} and H{\sub 2}O\par'
            r'{\field{\*\fldinst HYPERLINK "javascript:alert(1)"}{\fldrslt bad}} {\field{\*\fldinst PAGE}{\fldrslt 7}}'
            r"{\shp{\*\shpinst{\sp{\sn x}{\sv 1}}{\shptxt\pard Box text\par}}{\shprslt{\*\do\dptxbx{\dptxbxtext Box text\par}}}} tail\par")
    page = parse_rtf(rtf(body))
    assert page["markdown"] == ("Area 5 m²[^1] and H₂O\n\nbad 7 tail\n\nBox text\n\n"
                                "[^1]: See [the law](https://example.org/a?b=1&c=2).")
    assert page["links"] == [{"url": "https://example.org/a?b=1&c=2", "text": "the law"}]


def test_circled_numbers_that_word_draws_with_an_instruction():
    circle = r"{\field{\*\fldinst EQ \\o\\ac(\u9675?,3)}{\fldrslt}}"
    page = parse_rtf(rtf(circle + r" item {\field{\*\fldinst EQ \\f(1,2)}{\fldrslt}}\par"))
    assert page["markdown"] == "③ item"
    assert page["quality"]["unsupported_elements"] == {"equation": 1}


def test_what_nobody_sees_is_left_out_and_counted():
    body = (r"{\header page head\par}{\footer\pard\par}shown{\v secret}{\deleted gone}{\*\bkmkstart b}{\*\unknown data {x}}"
            r"{\*\annotation comment}{\xe{\v entry}}{\*\shppict{\pict\pngblip 89504e47}}{\nonshppict{\pict 00}}"
            r"{\object{\*\objdata 0105}{\result{\pict 00}}}\par{\upr{ansi}{\*\ud{\u44032?}}}\par")
    page = parse_rtf(rtf(body))
    assert page["markdown"] == "shown\n\n가"
    assert page["quality"]["unsupported_elements"] == {
        "comment": 1, "deleted_text": 1, "header": 1, "hidden_text": 1, "image": 1, "object": 1}


def test_properties_give_title_author_and_dates_but_no_publication_date():
    info = (rf"{{\info{{\title {korean('연간 보고서')}}}{{\author \u44608?\u52384?}}{{\operator x}}"
            r"{\creatim\yr2019\mo3\dy4\hr5}{\revtim\yr2020\mo13\dy1}}text\par")
    page = parse_rtf(rtf(info))
    assert (page["title"], page["authors"], page["created_at"]) == ("연간 보고서", ["김철"], "2019-03-04")
    assert page["published_at"] is None and "modified_at" not in page


def test_binary_data_is_skipped_by_its_length_only_when_the_length_is_true():
    picture = rb"{\rtf1 a{\pict\bin5 }{\x}} b}".replace(b"\\x", b"\\\\")
    assert parse_rtf(picture)["markdown"] == "a b"
    for size in (b"3", b"999999999", b"9999999999"):
        assert failure(rb"{\rtf1 a{\pict\bin" + size + rb" 12345} b}") == "unsupported_format"


@pytest.mark.parametrize("content, code", [
    (b"", "unsupported_format"), (b"plain", "unsupported_format"), (rb"{\rtf1 cut {\b off", "unsupported_format"),
    (rb"{\rtf1 {\pict 00", "unsupported_format"), (rb"{\rtf1 \par}", "empty"), (b"{\\rtf1 " + b"{" * 100_000, "parser_limit"),
    (b"{\\rtf1 " + b"a" * 50_000_000 + b"}", "parser_limit"), (b"{\\rtf1 " + b"{}" * 10_000_000 + b"}", "parser_limit"),
    (b"{\\rtf1 \\trowd" + b"\\cellx1" * 5000 + b"\\cell\\row}", "parser_limit"),
], ids=["nothing", "text", "cut", "cut_picture", "empty", "deep", "50mb", "groups", "cells"])
def test_broken_and_hostile_files_end_quickly_with_a_reason(content, code):
    started = time.process_time()
    assert failure(content) == code
    assert time.process_time() - started < 30


def test_a_huge_picture_costs_almost_nothing():
    started = time.process_time()
    line = b"00ff" * 32 + b"\r\n"
    page = parse_rtf(b"{\\rtf1 a{\\pict " + line * 380_000 + b"} b\\par}")
    assert page["markdown"] == "a b" and time.process_time() - started < 5


def test_random_damage_never_raises_anything_else():
    random.seed(5)
    whole = rtf(r"\trowd\clvmgf\cellx100\cellx200\pard\intbl a\cell b\cell\row\pard{\listtext 1.\tab}\ls1 x{\footnote n}\par"
                r'{\field{\*\fldinst HYPERLINK "http://a.b/"}{\fldrslt t}}\u-10179?\bin2 xx\par')
    for _ in range(1500):
        data = bytearray(whole)
        for _ in range(random.randint(1, 6)):
            at = random.randrange(5, len(data))
            data[at:at + random.randint(0, 9)] = bytes(random.choices(b"\\{}0129-abcprtx '", k=random.randint(0, 5)))
        try:
            parse_rtf(bytes(data))["markdown"].encode("utf-8")
        except DocumentParseError:
            pass


def test_three_hundred_pages_in_under_five_seconds():
    paragraph = rf"\pard\plain\f0\fs20 {{\rtlch\fcs1 \af0 \ltrch\fcs0 {korean('제출된 보고서의 내용을 확인하였다 ' * 2)}}}12.5% " * 3 + r"\par"
    content = rtf(paragraph * 3000)
    started = time.process_time()
    page = parse_rtf(content)
    assert time.process_time() - started < 5 and page["markdown"].count("12.5%") == 9000
