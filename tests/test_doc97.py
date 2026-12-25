"""Word 97-2003: the exact text of written documents, and refusal instead of damage."""

import random
import struct
import time

import pytest

from local_crawler import doc97
from local_crawler.document_base import DocumentParseError
from local_crawler.doc97 import parse_doc
from local_crawler.office97 import number_text
from local_crawler.ole_file import OleFile
from office97_writer import (DELETED, HIDDEN, SPECIAL, P, cell, doc, drawing, field, fonts, level, lists, notes, ole, options,
                             plc, positions, record, row_end, shape, sprm, style, summary)

HEADINGS = [style("표준", sti=0), style("제목 1", sti=1, base=0), style("제목 2", sti=2, base=0),
            style("내 제목", base=1), style("제목", sti=62, base=0), style("개요", base=0, para=sprm(0x2640, 2)),
            style("숨은 글", base=0, char=HIDDEN), style("숨김 문자", kind=2, char=HIDDEN)]


def text(content: bytes) -> str:
    return parse_doc(content)["markdown"]


def omitted(content: bytes) -> dict:
    return parse_doc(content)["quality"]["unsupported_elements"]


def refused(content: bytes) -> tuple[str, str]:
    with pytest.raises(DocumentParseError) as caught:
        parse_doc(content)
    return caught.value.code, str(caught.value).split(":")[0]


def item(value: str, number: int, depth: int = 0, **more) -> P:
    return P(value, props=sprm(0x460B, number) + sprm(0x260A, depth), **more)


# -- text and paragraphs -------------------------------------------------------------------------------------------------

def test_paragraphs_headings_and_properties():
    body = [P("사업 안내", style=4), P("1장 개요", style=1), P("2절", style=2), P("이어받은 제목", style=3), P("수준으로 정한 제목", style=5),
            P("예산은 1,234,567원(12.5%)이다."), P("직접 수준", props=sprm(0x2640, 3))]
    page = parse_doc(doc(body, styles=HEADINGS, extra={"\x05SummaryInformation": summary("안내서", "홍길동", 131000000000000000)}))
    assert page["markdown"] == ("# 사업 안내\n\n# 1장 개요\n\n## 2절\n\n# 이어받은 제목\n\n### 수준으로 정한 제목\n\n"
                                "예산은 1,234,567원(12.5%)이다.\n\n#### 직접 수준")
    assert (page["title"], page["authors"], page["created_at"]) == ("안내서", ["홍길동"], "2016-02-15T08:53:20Z")
    assert page["title_provenance"] == "Word summary information" and page["quality"]["status"] == "extracted"


def test_title_falls_back_to_the_first_heading():
    page = parse_doc(doc([P("머리말"), P("첫 제목", style=1)], styles=HEADINGS))
    assert (page["title"], page["title_provenance"]) == ("첫 제목", "Word heading")


def test_a_long_heading_paragraph_is_text():
    assert text(doc([P("가" * 600, style=1)], styles=HEADINGS)) == "가" * 600


def test_hidden_and_deleted_text_is_not_shown():
    shown = sprm(0x083C, 0)
    body = [P("보임 ", ("숨김", HIDDEN), ("지움", DELETED), ("더함", sprm(0x0801, 1)), " 끝"), P("숨은 문단", style=6),
            P(("드러냄", shown), style=6, mark=shown), P(("반대", sprm(0x083C, 0x81)), style=6, mark=shown),
            P(("문자 스타일", sprm(0x4A30, 7)), "남음"), P("앞", mark=DELETED), P("뒤"), P("가림", mark=HIDDEN), P("이음")]
    assert text(doc(body, styles=HEADINGS)) == "보임 더함 끝\n\n드러냄\n\n반대\n\n남음\n\n앞뒤\n\n가림이음"


def test_special_characters():
    symbol = sprm(0x6A09, struct.pack("<2H", 1, 0xF061)) + SPECIAL
    unknown = sprm(0x6A09, struct.pack("<2H", 2, 0xF041)) + SPECIAL
    body = [P("가\t나\x0b다"), P("끊지\x1e않는\x1f하이픈"), P(("(", symbol), " (괄호)"), P(("\uf0fc", sprm(0x4A4F, 3)), " 확인"),
            P(("(", unknown)), P("쪽\x0c나눔"), P("앞쪽", end="\x0c"), P("\U00020000 𝄞"), P("a < b, <script>, # 아님"), P("# 제목 아님"),
            P("---")]
    page = parse_doc(doc(body, tables={15: fonts("바탕", "Symbol", "Odd", "Wingdings")}))
    assert page["markdown"] == ("가\t나  \n다\n\n끊지-않는하이픈\n\nα (괄호)\n\n✓ 확인\n\n\uf041\n\n쪽  \n나눔\n\n앞쪽\n\n\U00020000 𝄞\n\n"
                                "a < b, \\<script>, # 아님\n\n\\# 제목 아님\n\n\\---")
    assert page["quality"]["unsupported_elements"] == {"symbol": 1}


def test_fast_saved_pieces_code_pages_and_piece_changes():
    body = [P("Caf\u00e9 \u201cquoted\u201d \u20ac5"), P("한글 조각"), P("지워진 조각"), P("숨은 조각")]
    sizes = [len(para.text) for para in body]
    pieces = [(sizes[0], True, b"\0\0"), (sizes[1], False, b"\0\0"), (sizes[2] - 1, False, struct.pack("<H", 0x41 << 1 | 1 << 8)),
              (1, False, b"\0\0"), (sizes[3] - 1, False, struct.pack("<H", 1)), (1, False, b"\0\0")]
    assert text(doc(body, pieces=pieces, prcs=[HIDDEN])) == "Café “quoted” €5\n\n한글 조각"


def test_long_property_lists_in_the_data_stream():
    outline = sprm(0x2640, 1)
    data = bytes(8) + struct.pack("<H", len(outline)) + outline
    assert text(doc([P("큰 문단", props=sprm(0x6646, 8))], data=data)) == "## 큰 문단"
    loop = struct.pack("<H", 6) + sprm(0x6646, 0)
    assert text(doc([P("돌고 도는", props=sprm(0x6646, 0))], data=loop)) == "돌고 도는"


# -- fields --------------------------------------------------------------------------------------------------------------

def test_fields_show_their_result_and_never_the_instruction():
    body = [P("쪽 ", *field(" PAGE ", "7"), " / ", *field(' DATE \\@ "yyyy" ', "2024")),
            P(*field(' HYPERLINK "https://example.org/a b(1)" \\o "도움말" ', "누리집"), " 참고"),
            P(*field(' HYPERLINK "javascript:alert(1)" ', "위험")), P(*field(' HYPERLINK \\l "_Toc1" ', "안쪽 ", *field(" PAGEREF _Toc1 ", "3"))),
            P(*field(' INCLUDETEXT "c:\\\\x" ')), P("색인", *field(' XE "낱말" ')), P(*field(" SYMBOL 97 \\f \"Symbol\" ")),
            P(*field(" EQ \\f(1,2) "))]
    page = parse_doc(doc(body))
    assert page["markdown"] == ("쪽 7 / 2024\n\n[누리집](https://example.org/a%20b%281%29) 참고\n\n위험\n\n안쪽 3\n\n색인\n\nα")
    assert page["links"] == ["https://example.org/a b(1)"]
    assert page["quality"]["unsupported_elements"] == {"equation": 1, "field_without_result": 1}


def test_a_link_over_two_paragraphs_and_a_hidden_field():
    body = [P(("\x13", SPECIAL), ' HYPERLINK "https://example.org/" ', ("\x14", SPECIAL), "첫 줄"), P("둘째 줄", ("\x15", SPECIAL), " 끝"),
            P("앞", ("\x13", SPECIAL + HIDDEN), (" TOC ", HIDDEN), ("\x14", SPECIAL + HIDDEN), ("숨김", HIDDEN), ("\x15", SPECIAL + HIDDEN), "뒤")]
    assert text(doc(body)) == "[첫 줄](https://example.org/)\n\n[둘째 줄](https://example.org/) 끝\n\n앞뒤"


def form(kind: int, chosen: int, entries: list[str] = ()) -> bytes:
    data = struct.pack("<I3H", 0xFFFFFFFF, kind | chosen << 2, 0, 0) + struct.pack("<HH", 0, 0)
    data += struct.pack("<H", 0) + struct.pack("<HH", 0, 0) * 5 if kind else b""
    if kind == 2:
        data += struct.pack("<3H", 0xFFFF, len(entries), 0)
        data += b"".join(struct.pack("<H", len(entry)) + entry.encode("utf-16-le") for entry in entries)
    return struct.pack("<IH", 0x44 + len(data), 0x44) + bytes(62) + data


def test_form_fields_show_their_state():
    yes, no, menu = form(1, 1), form(1, 0), form(2, 1, ["서울", "부산"])
    data = yes + no + menu

    def box(name: str, at: int) -> list:
        return [("\x13", SPECIAL), f" {name} ", ("\x01", sprm(0x6A03, at) + sprm(0x0806, 1)), ("\x15", SPECIAL)]

    body = [P(*box("FORMCHECKBOX", 0), " 동의 ", *box("FORMCHECKBOX", len(yes)), " 거부"),
            P("지역: ", *box("FORMDROPDOWN", len(yes) + len(no)))]
    assert text(doc(body, data=data)) == "☒ 동의 ☐ 거부\n\n지역: 부산"


def test_pictures_and_objects_are_counted():
    rule = record(0xF004, [record(0xF00A, struct.pack("<2I", 1, 0xA00), 1, 2), options({0x3BF: 0x08000800})])
    data = struct.pack("<IH", 0x44 + len(rule), 0x44) + bytes(62) + rule
    picture = sprm(0x6A03, 0x7000) + SPECIAL
    body = [P("그림 ", ("\x01", picture)), P(*field(" EMBED Equation.3 ", ("\x01", picture))), P(*field(" EMBED Excel.Sheet.8 ", ("\x01", picture))),
            P(*field(" EMBED MSGraph.Chart.8 ", ("\x01", picture))), P(("\x01", sprm(0x6A03, 0) + SPECIAL)), P(("\x01", picture + HIDDEN), "끝")]
    page = parse_doc(doc(body, data=data))
    assert page["markdown"] == "그림\n\n끝"
    assert page["quality"]["unsupported_elements"] == {"chart": 1, "embedded_object": 1, "equation": 1, "image": 1}
    assert page["quality"]["status"] == "limited"


# -- lists ---------------------------------------------------------------------------------------------------------------

def test_numbers_as_the_page_shows_them():
    tables = lists([[level("\0."), level("\0.\1", 0), level("(\2)", 24)] + [level("")] * 6, [level("제\0조", 0, start=3)],
                    [level("\uf0b7", 0x17)] + [level("o", 0x17)] * 8], [(0, {}), (1, {}), (2, {}), (0, {0: 5})])
    body = [item("하나", 1), item("하나의 하나", 1, 1), item("깊은 하나", 1, 2), item("깊은 둘", 1, 2), item("하나의 둘", 1, 1), item("둘", 1),
            item("둘의 하나", 1, 1), P("사이 글"), item("목적", 2), item("정의", 2), item("점", 3), item("작은 점", 3, 1), item("다시", 4), item("이어서", 1)]
    assert text(doc(body, tables=tables)) == (
        "1. 하나\n   - 1.1 하나의 하나\n     - (가) 깊은 하나\n     - (나) 깊은 둘\n   - 1.2 하나의 둘\n2. 둘\n   - 2.1 둘의 하나\n\n사이 글\n\n"
        "- 제3조 목적\n- 제4조 정의\n- 점\n  - 작은 점\n\n5. 다시\n6. 이어서")


def test_numbered_headings_legal_numbers_and_restart():
    tables = lists([[level("제\0장", 1), level("\0.\1", 0, legal=True), level("\2)", 4, restart=0)] + [level("")] * 6], [(0, {})])
    body = [item("총칙", 1, style=1), item("정의", 1, 1, style=2), item("가", 1, 2), item("목적", 1, 1, style=2), item("나", 1, 2)]
    assert text(doc(body, styles=HEADINGS, tables=tables)) == "# 제I장 총칙\n\n## 1.1 정의\n\n- a) 가\n\n## 1.2 목적\n\n- b) 나"


def test_an_unknown_list_is_counted_and_keeps_the_text():
    page = parse_doc(doc([item("글", 9)]))
    assert page["markdown"] == "글" and page["quality"]["unsupported_elements"] == {"list_number": 1}


@pytest.mark.parametrize("style_number, shown", [(0, "12"), (1, "XII"), (4, "l"), (5, "12th"), (6, "Twelve"), (7, "Twelfth"), (11, "十二"),
                                                 (18, "⑫"), (22, "12"), (24, "타"), (25, "ㅌ"), (30, "乙"), (41, "일이"), (42, "십이"),
                                                 (43, "열둘"), (57, "- 12 -"), (200, None)])
def test_number_formats(style_number, shown):
    assert number_text(12, style_number) == shown


# -- tables --------------------------------------------------------------------------------------------------------------

def test_a_plain_table_keeps_every_number():
    body = [P("표 1"), cell("구분"), cell("2023"), cell("2024"), row_end([0, 1000, 2000, 3000], extra=sprm(0x3404, 1)),
            cell("예산"), cell("1,234"), cell("-5.6%"), row_end([0, 1000, 2000, 3000]),
            cell("두 줄", last=False), cell("의 칸"), cell(""), cell("a|b"), row_end([0, 1000, 2000, 3000]), P("끝")]
    assert text(doc(body)) == ("표 1\n\n| 구분 | 2023 | 2024 |\n| --- | --- | --- |\n| 예산 | 1,234 | -5.6% |\n| 두 줄<br>의 칸 |  | a\\|b |\n\n끝")


def test_merged_cells():
    body = [cell("지역"), cell("인구"), cell(""), row_end([0, 1000, 2000, 3000], [0x60, 2, 1]),
            cell(""), cell("남"), cell("여"), row_end([0, 1010, 1995, 3000], [0x20, 0, 0]),
            cell("합계 30"), cell("15"), row_end([0, 2000, 3000])]
    assert text(doc(body)) == ('<table>\n<tr><td rowspan="2">지역</td><td colspan="2">인구</td></tr>\n<tr><td>남</td><td>여</td></tr>\n'
                               '<tr><td colspan="2">합계 30</td><td>15</td></tr>\n</table>')


def test_text_under_a_merge_is_counted_and_changes_after_the_definition_count():
    body = [cell("위"), cell("가"), row_end([0, 1000, 2000], [0x60, 0]), cell("가려짐"), cell("나"), row_end([0, 1000, 2000], [0x20, 0]),
            cell("넓게"), cell(""), row_end([0, 1000, 2000], extra=sprm(0x5624, struct.pack("2B", 0, 2)))]
    page = parse_doc(doc(body))
    assert page["markdown"] == ('<table>\n<tr><td rowspan="2">위</td><td>가</td></tr>\n<tr><td>나</td></tr>\n<tr><td colspan="2">넓게</td></tr>\n'
                                '</table>')
    assert page["quality"]["unsupported_elements"] == {"covered_cell_text": 1}


def test_nested_tables_deleted_rows_and_lists_in_cells():
    tables = lists([[level("\0)", 24)] + [level("")] * 8], [(0, {})])
    number = sprm(0x460B, 1) + sprm(0x260A, 0)
    body = [cell("바깥", last=False), cell("안 1", depth=2), cell("안 2", depth=2), row_end([0, 500, 900], depth=2), cell("다음"),
            cell("첫째", last=False, props=number), cell("둘째", props=number), row_end([0, 1000, 2000]),
            cell("지운 줄"), cell("x"), P(end="\x07", mark=DELETED, props=row_end([0, 1000, 2000]).props)]
    page = parse_doc(doc(body, tables=tables))
    assert page["markdown"] == "|  |  |\n| --- | --- |\n| 바깥<br>안 1 \\| 안 2<br>다음 | 가) 첫째<br>나) 둘째 |"
    assert any("Nested" in warning for warning in page["warnings"])


def test_a_table_without_its_row_mark_keeps_the_text():
    assert text(doc([cell("하나"), cell("둘"), P("뒤")])) == "|  |  |\n| --- | --- |\n| 하나 | 둘 |\n\n뒤"


# -- notes, headers, boxes ------------------------------------------------------------------------------------------------

def test_footnotes_endnotes_and_headers():
    mark = ("\x02", SPECIAL)
    body = [P("본문", mark, " 계속", mark, "."), P("끝말", ("\x05", SPECIAL))]
    story = [P(mark, " 첫 각주 10%"), P(mark, " 둘째")]
    tables = notes(body, story, first=2) | {4: plc([0, 1], [bytes(30)])}
    tables[11] = plc([0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 9, 9, 9, 10], [])
    page = parse_doc(doc(body, footnotes=story, headers=[P("머리글\r"), P("꼬리\r")], tables=tables))
    assert page["markdown"] == "본문[^1] 계속[^2].\n\n끝말\n\n[^1]: 첫 각주 10%\n\n[^2]: 둘째"
    assert page["quality"]["unsupported_elements"] == {"comment": 1, "footer": 1, "header": 1}

    body = [P("글", ("*", b"")), P("끝")]
    end = [P("* 미주")]
    places = positions(body, "*")
    tables = {46: plc([*places, 5], [struct.pack("<H", 0)]), 47: plc([0, 5, 6], [])}
    assert text(doc(body, endnotes=end, tables=tables)) == "글*[^e*1]\n\n끝\n\n[^e*1]: * 미주"


def test_text_boxes_stand_after_the_body():
    def anchor(number: int) -> bytes:
        return struct.pack("<I", number) + bytes(22)

    def story(number: int, free: int = 0) -> bytes:
        return struct.pack("<2iHiI", 1, 0, free, 0, number) + bytes(4)

    body = [P("앞", ("\x08", SPECIAL), " 본문"), P(("\x08", SPECIAL), "뒤", ("\x08", SPECIAL), ("\x08", SPECIAL + HIDDEN), ("\x08", SPECIAL))]
    boxes = [P("상자 둘"), P("상자 하나"), P("숨은 상자"), P("")]
    shapes = [shape(11, values={0x80: 1}), shape(12, values={0x80: 2}), shape(13, values={0xC0: "글맵시\0".encode("utf-16-le")}),
              shape(14, values={0x80: 3}), shape(15, values={0x104: 1})]
    places = positions(body, "\x08")
    tables = {40: plc([*places, 99], [anchor(number) for number in (12, 11, 13, 14, 15)]),
              50: record(0xF000, [record(0xF006, bytes(16))]) + b"\0" + drawing(shapes),
              56: plc([0, 5, 11, 17, 18, 20], [story(11), story(12), story(14), story(0, 1), story(0)])}
    page = parse_doc(doc(body, boxes=boxes, tables=tables))
    assert page["markdown"] == "앞 본문\n\n뒤\n\n상자 하나\n\n상자 둘\n\n글맵시"
    assert page["quality"]["unsupported_elements"] == {"image": 1}
    assert page["warnings"][0].startswith("Text boxes")


# -- what is refused -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("content, code, token", [
    (b"", "unsupported_format", "doc_invalid_input"),
    (b"{\\rtf1 text}", "unsupported_format", "doc_is_rtf"),
    (b"\xef\xbb\xbf\r\n<HTML><body>x", "unsupported_format", "doc_is_html"),
    ("\ufeff<html xmlns:w='x'>".encode("utf-16-le"), "unsupported_format", "doc_is_html"),
    (b"MIME-Version: 1.0\r\n", "unsupported_format", "doc_is_mhtml"),
    (b"PK\x03\x04....word/document.xml", "unsupported_format", "doc_is_docx"),
    (b"%PDF-1.4", "unsupported_format", "doc_is_pdf"),
    (b"plain text", "unsupported_format", "doc_not_ole"),
    (ole({"FileHeader": b"HWP Document File"}), "unsupported_format", "doc_is_hwp"),
    (ole({"Workbook": bytes(10)}), "unsupported_format", "doc_is_xls"),
    (ole({"EncryptedPackage": bytes(10), "EncryptionInfo": bytes(10)}), "encrypted_document", "doc_encrypted"),
    (doc([P("비밀")], flags=0x0300), "encrypted_document", "doc_encrypted"),
    (doc([P("비밀")], flags=0x8300), "encrypted_document", "doc_encrypted"),
    (doc([P("옛 글")], version=0x68), "unsupported_format", "doc_word95"),
    (doc([P("")]), "empty", "doc97_no_text"),
], ids=lambda value: value if isinstance(value, str) else "file")
def test_refusals_name_their_reason(content, code, token):
    assert refused(content) == (code, token)


def test_limits(monkeypatch):
    monkeypatch.setattr(doc97, "MAX_TEXT_UNITS", 10)
    assert refused(doc([P("열 글자가 넘는 글입니다")])) == ("parser_limit", "doc_text_limit")
    monkeypatch.undo()
    deep = [P(*[("\x13", SPECIAL)] * 100, "글")]
    assert refused(doc(deep)) == ("parser_limit", "doc_field_depth")
    marks = [P(*[("\x02", SPECIAL)] * 50)]
    repeated = notes(marks, [P("")] * 50, first=2) | {3: plc([0, 100_000] * 25 + [0], [])}
    monkeypatch.setattr(doc97, "MAX_TEXT_UNITS", 200_000)
    content = doc(marks, footnotes=[P(("숨김 " * 33_333, HIDDEN))], tables=repeated)
    assert refused(content) == ("parser_limit", "doc_work_limit")
    monkeypatch.undo()
    table = [cell("깊다", depth=1_000_000, last=False), P("끝")]
    assert "깊다" in text(doc(table))


# -- damage --------------------------------------------------------------------------------------------------------------

def rich() -> bytes:
    mark = ("\x02", SPECIAL)
    tables = lists([[level("\0."), level("\0.\1")] + [level("")] * 7], [(0, {0: 2})])
    body = [P("제목", style=1), item("하나", 1), item("둘", 1, 1), P("글", mark, *field(' HYPERLINK "https://example.org" ', "링크")),
            cell("가"), cell("나", last=False), cell("안", depth=2), row_end([0, 500], depth=2), cell("다"), row_end([0, 1000, 2000], [0x60, 0]),
            cell(""), cell("라"), row_end([0, 1000, 2000], [0x20, 0]), P("상자", ("\x08", SPECIAL), ("\x01", sprm(0x6A03, 0) + SPECIAL))]
    story, boxes = [P(mark, " 각주")], [P("상자 글"), P("")]
    tables |= notes(body, story, first=2) | {15: fonts("바탕", "Symbol")}
    tables[40] = plc([*positions(body, "\x08"), 200], [struct.pack("<I", 11) + bytes(22)])
    tables[50] = record(0xF000, [record(0xF006, bytes(16))]) + b"\0" + drawing([shape(11, values={0x80: 1})])
    tables[56] = plc([0, 5, 6], [struct.pack("<2iHiI", 1, 0, 0, 0, number) + bytes(4) for number in (11, 0)])
    rule = record(0xF004, [record(0xF00A, struct.pack("<2I", 1, 0xA00), 1, 2), options({0x3BF: 1})])
    return doc(body, styles=HEADINGS, footnotes=story, boxes=boxes, tables=tables,
               data=struct.pack("<IH", 0x44 + len(rule), 0x44) + bytes(62) + rule,
               extra={"\x05SummaryInformation": summary("제목", "글쓴이", 131000000000000000)})


def survives(content: bytes) -> bool:
    try:
        parse_doc(content)
        return True
    except DocumentParseError:
        return False


def test_random_length_fields_are_survived():
    content, chance, started = rich(), random.Random(97), time.process_time()
    assert "상자 글" in text(content)
    used = [at for at in range(0, len(content) - 4) if any(content[at:at + 4])]
    opened = 0
    for _ in range(2000):
        broken = bytearray(content)
        for _ in range(chance.randint(1, 4)):
            size = chance.choice((1, 2, 4))
            value = chance.choice((0, 1, 0x7F, 0xFF, 0xFFFF, 0x7FFFFFFF, 0xFFFFFFFF, chance.getrandbits(32)))
            at = chance.choice(used)
            broken[at:at + size] = (value & (1 << 8 * size) - 1).to_bytes(size, "little")
        opened += survives(bytes(broken))
    assert 500 < opened < 2000
    assert time.process_time() - started < 60


def test_truncated_files_are_survived():
    content = rich()
    for size in range(0, len(content), 97):
        survives(content[:size])


def test_cyclic_sector_chains_end():
    content = bytearray(rich())
    fat, = struct.unpack_from("<I", content, 76)
    for sector in range(0, 60):
        broken = bytearray(content)
        struct.pack_into("<I", broken, 512 + fat * 512 + 4 * sector, max(0, sector - 1))
        survives(bytes(broken))
    struct.pack_into("<I", content, 44, 0x7FFFFFFF)
    assert refused(bytes(content))[1] == "doc_invalid_container"


def test_false_piece_tables_are_refused():
    def broken(count: int, change) -> bytes:
        body = [P("하나"), P("둘")]
        found = ole_streams(doc(body, pieces=[(3, False, b"\0\0"), (2, False, b"\0\0")]))
        start, _ = struct.unpack_from("<2I", found["WordDocument"], 154 + 8 * 33)
        table = bytearray(found["1Table"])
        change(table, start + 5)
        return ole({**found, "1Table": bytes(table)})

    past = broken(2, lambda table, at: struct.pack_into("<I", table, at + 12 + 2, 0x3FFFFFF0))
    gap = broken(2, lambda table, at: struct.pack_into("<I", table, at + 4, 0))
    none = broken(2, lambda table, at: struct.pack_into("<I", table, at - 4, 0))
    kind = broken(2, lambda table, at: struct.pack_into("<B", table, at - 5, 9))
    assert {refused(content) for content in (past, gap, none, kind)} == {("unsupported_format", "doc_damaged")}


def ole_streams(content: bytes) -> dict[str, bytes]:
    box = OleFile(content)
    return {name: box.read(name) for name in ("WordDocument", "1Table", "Data", "\x05SummaryInformation") if box.exists(name)}


def test_a_large_document_is_read_quickly():
    body = [P(f"문단 {number}: 값 {number * 7:,}원 " + "글 " * 40) for number in range(10_000)]
    started = time.process_time()
    assert text(doc(body)).count("문단") == 10_000
    assert time.process_time() - started < 15
