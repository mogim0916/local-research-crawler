"""The binary .hwp reader, end to end on documents made by tests/hwp5_writer.py."""
import struct
import time
import tracemalloc

import pytest

from hwp5_writer import (  # noqa: E402
    Ctrl, FieldEnd, R, auto_number, bullet, cell, compound, deflate, equation, field, file_header, grid, hwp,
    note, numbering, para, para_shape, records, section_definition, shape_object, style, summary, table, textbox,
)
from local_crawler import hwp5  # noqa: E402
from local_crawler.document_base import DocumentParseError  # noqa: E402
from local_crawler.hwp5 import parse_hwp5  # noqa: E402


def read(*paragraphs, **kwargs) -> dict:
    return parse_hwp5(hwp(list(paragraphs), **kwargs))


def refused(content: bytes) -> DocumentParseError:
    with pytest.raises(DocumentParseError) as caught:
        parse_hwp5(content)
    return caught.value


# --- text ---------------------------------------------------------------------------------------------------

def test_text_and_control_characters_arrive_exactly():
    result = read(para("예산 1,234억 원(△3.5%)\t2026. 12. 23.\n다음\u00a0줄\u3000끝"), para("Ünïcode 漢字 𝛼 😀"))
    assert result["markdown"] == "예산 1,234억 원(△3.5%)\t2026. 12. 23.\n다음\u00a0줄\u3000끝\n\nÜnïcode 漢字 𝛼 😀"
    assert result["engine"] == "hwp5" and result["quality"]["status"] == "extracted"


def test_uncompressed_document_and_several_sections_in_order():
    content = hwp([para("첫째 구역")], [para("둘째 구역")], [para("셋째 구역")], flags=0)
    result = parse_hwp5(content)
    assert result["markdown"] == "첫째 구역\n\n둘째 구역\n\n셋째 구역"
    assert result["section_count"] == 3


def test_indentation_never_becomes_code_and_markup_stays_text():
    result = read(para("      들여 쓴 문단"), para("# 번호 아님"), para("> 인용 아님"), para("<b>굵게</b> <표 1>"))
    assert result["markdown"] == "들여 쓴 문단\n\n\\# 번호 아님\n\n\\> 인용 아님\n\n\\<b>굵게\\</b> <표 1>"


def test_large_record_uses_extended_size():
    long_text = "가" * 5000
    assert read(para(long_text))["markdown"] == long_text


def test_private_use_characters_are_kept_with_a_warning():
    result = read(para("옛한글 \ue0bc 글"))
    assert "\ue0bc" in result["markdown"]
    assert any("Private-use" in warning for warning in result["warnings"])


# --- tables -------------------------------------------------------------------------------------------------

def test_plain_table_with_empty_cell_and_every_number():
    result = read(para(grid(["구분", "2025", "2026"], ["인원", "", "12,345"])))
    assert result["markdown"] == ("|  |  |  |\n| --- | --- | --- |\n| 구분 | 2025 | 2026 |\n| 인원 |  | 12,345 |")


def test_repeated_title_row_is_the_header():
    result = read(para(grid(["가", "나"], ["1", "2"], repeat_header=True)))
    assert result["markdown"] == "| 가 | 나 |\n| --- | --- |\n| 1 | 2 |"


def test_merged_cells_become_an_html_table():
    merged = table([cell(0, 0, para("합계"), rowspan=2), cell(0, 1, para("100"), colspan=2),
                    cell(1, 1, para("40")), cell(1, 2, para("60"))], rows=2, columns=3)
    assert read(para(merged))["markdown"] == (
        '<table>\n<tr><td rowspan="2">합계</td><td colspan="2">100</td></tr>\n<tr><td>40</td><td>60</td></tr>\n'
        "</table>")


def test_nested_tables_keep_all_text_in_order():
    inner = grid(["ㄱ", "1.5"], ["ㄴ", "2.5"])
    outer = table([cell(0, 0, para("앞"), para(inner), para("뒤")), cell(0, 1, para("오른쪽"))], columns=2)
    assert read(para(outer))["markdown"].splitlines()[-1] == "| 앞<br>ㄱ \\| 1.5<br>ㄴ \\| 2.5<br>뒤 | 오른쪽 |"


def test_one_cell_frame_keeps_the_table_inside_it():
    frame = table([cell(0, 0, para("상자 제목"), para(grid(["a", "b"])))])
    assert read(para(frame))["markdown"] == "상자 제목\n\n|  |  |\n| --- | --- |\n| a | b |"


def test_captions_stand_above_or_below_with_their_number():
    above = grid(["x", "y"], caption=[para("표 ", auto_number(4, 3), ". 위 제목")], caption_below=False)
    below = grid(["p", "q"], caption=[para("아래 설명")])
    markdown = read(para(above), para(below))["markdown"]
    assert markdown.index("표 3. 위 제목") < markdown.index("| x | y |")
    assert markdown.index("| p | q |") < markdown.index("아래 설명")


def test_text_around_a_table_keeps_reading_order():
    result = read(para("앞 글 ", grid(["a", "b"]), " 뒤 글"))
    assert result["markdown"] == "앞 글\n\n|  |  |\n| --- | --- |\n| a | b |\n\n뒤 글"


def test_huge_span_is_refused():
    broken = table([cell(0, 0, para("x"), colspan=60000), cell(1, 0, para("y"))], rows=2)
    assert "span" in str(refused(hwp([para(broken)])))


def test_sparse_table_with_huge_addresses_is_refused():
    broken = table([cell(0, 0, para("x")), cell(60000, 60000, para("y"))])
    assert refused(hwp([para(broken)])).code == "parser_limit"


# --- notes, boxes, objects -----------------------------------------------------------------------------------

def test_footnotes_and_endnotes_are_marked_and_listed_after_the_section():
    result = read(para("본문", note("fn  ", para(auto_number(1, 1), " 각주 내용"), para("둘째 줄")), " 계속"),
                  para("끝", note("en  ", para(auto_number(2, 1), " 미주 내용"))))
    assert result["markdown"] == ("본문[^1] 계속\n\n끝[^2]\n\n[^1]: 각주 내용\n    둘째 줄\n\n[^2]: 미주 내용")


def test_note_inside_a_table_cell():
    inside = table([cell(0, 0, para("값", note("fn  ", para("출처: 통계청")))), cell(0, 1, para("7"))], columns=2)
    markdown = read(para(inside))["markdown"]
    assert "| 값[^1] | 7 |" in markdown and "[^1]: 출처: 통계청" in markdown


def test_textbox_text_is_read_and_pictures_and_shapes_are_counted():
    result = read(para("앞"), para(textbox(para("글상자 안 9,999"))), para(shape_object(85)),
                  para(shape_object(84)), para(shape_object(78)),
                  para(shape_object(85, caption=[para("그림 1 설명")])))
    assert result["markdown"] == "앞\n\n글상자 안 9,999\n\n그림 1 설명"
    assert result["quality"]["unsupported_elements"] == {"drawing": 1, "image": 2, "ole_object": 1}
    assert result["quality"]["status"] == "limited"


def test_text_art_keeps_its_words():
    art = shape_object(90, b"\0" * 32 + struct.pack("<H", 3) + "글맵시".encode("utf-16-le"))
    assert read(para(art))["markdown"] == "글맵시"


def test_headers_footers_hidden_comments_and_page_numbers_are_counted_not_shown():
    hidden = Ctrl("tcmt", b"\0" * 4, [*_list(para("숨은 설명 본문"))], code=15)
    head = Ctrl("head", b"\0" * 12, _list(para("머리말 글")), code=16)
    foot = Ctrl("foot", b"\0" * 12, _list(para("꼬리말 글")), code=16)
    page = Ctrl("pgnp", b"\0" * 8, code=21)
    result = read(para(head, foot, "본문만", hidden, page))
    assert result["markdown"] == "본문만"
    assert result["quality"]["unsupported_elements"] == {"footer": 1, "header": 1, "hidden_comment": 1,
                                                         "page_number": 1}


def _list(*paragraphs):
    return [R(72, struct.pack("<II", len(paragraphs), 0)), *paragraphs]


def test_memo_is_counted_and_its_text_not_shown():
    body = [para(field("%%me"), "지적한 곳", FieldEnd())]
    tail = [R(93, b"\0" * 4), *_list(para("메모 내용"))]
    content = hwp([], raw_sections=[deflate(records(body + tail))])
    result = parse_hwp5(content)
    assert result["markdown"] == "지적한 곳"
    assert result["quality"]["unsupported_elements"] == {"memo": 1}


def test_equations_are_given_as_script_and_counted():
    result = read(para("면적은 ", equation("S= pi r^2"), " 이다"))
    assert result["markdown"] == "면적은 [수식: S= pi r^2] 이다"
    assert result["equation_count"] == 1


def test_ruby_and_overlapping_characters_keep_their_characters():
    ruby = Ctrl("tdut", struct.pack("<H", 2) + "漢字".encode("utf-16-le") + struct.pack("<H", 2)
                + "한자".encode("utf-16-le") + b"\0" * 20, code=23)
    over = Ctrl("tcps", struct.pack("<H", 2) + "인①".encode("utf-16-le") + b"\0" * 4, code=23)
    assert read(para(ruby, " ", over))["markdown"] == "漢字(한자) 인①"


def test_hyperlinks_keep_their_address_and_only_safe_schemes():
    result = read(para("보기: ", field("%hlk", "https\\://example.go.kr/a?b=1;1;0;0;"), "[안내] 누리집",
                       FieldEnd(), " / ", field("%hlk", "javascript\\:alert(1);1;0;0;"), "위험", FieldEnd()))
    assert result["markdown"] == "보기: [\\[안내\\] 누리집](https://example.go.kr/a?b=1) / 위험"
    assert result["links"] == [{"url": "https://example.go.kr/a?b=1", "text": "[안내] 누리집"}]


def test_control_without_record_and_record_without_character_are_not_silent():
    orphan = para("글")
    orphan.children.append(textbox(para("남은 상자")).record)
    lost = para("앞", Ctrl("tbl "), "뒤")
    del lost.children[1:]
    result = read(orphan, lost)
    assert result["markdown"] == "글\n\n남은 상자\n\n앞뒤"
    assert result["quality"]["unsupported_elements"] == {"missing_control": 1}


def test_tracked_changes_are_announced():
    result = read(para("글"), flags=1 | 1 << 14)
    assert result["quality"]["unsupported_elements"] == {"tracked_change": 1}


# --- headings and numbering ----------------------------------------------------------------------------------

def test_official_document_marks_are_computed_from_the_numbering():
    korean = numbering(["^1.", "^2.", "^3)", "(^4)", "(^5)", "^6"], [0, 8, 0, 8, 0, 1])
    info = [korean, bullet("□"), bullet("○"), para_shape(),
            *(para_shape(2, level, 1) for level in range(6)), para_shape(3, 0, 1), para_shape(3, 0, 2)]
    body = [para("총칙", shape=1), para("목적", shape=2), para("범위", shape=2), para("대상", shape=3),
            para("세부", shape=4), para("항목", shape=5), para("끝", shape=6), para("다음 장", shape=1),
            para("새 가", shape=2), para("네모", shape=7), para("동그라미", shape=8)]
    assert read(*body, docinfo=info)["markdown"].split("\n\n") == [
        "1. 총칙", "가. 목적", "나. 범위", "1) 대상", "(가) 세부", "(1) 항목", "① 끝", "2. 다음 장", "가. 새 가",
        "□ 네모", "○ 동그라미"]


def test_number_path_start_values_and_other_shapes():
    path = numbering(["^1", "^n", "^N"], [2, 0, 4], starts=[3, 1, 1, 1, 1, 1, 1])
    shapes = numbering(["제^1장", "^2"], [12, 13])
    info = [path, shapes, para_shape(2, 0, 1), para_shape(2, 1, 1), para_shape(2, 2, 1), para_shape(2, 0, 2),
            para_shape(2, 1, 2)]
    body = [para("a", shape=0), para("b", shape=1), para("c", shape=2)]
    body += [para(str(i), shape=3) for i in range(11)] + [para("d", shape=4)]
    lines = read(*body, docinfo=info)["markdown"].split("\n\n")
    assert lines[:3] == ["III a", "III.1 b", "III.1.A. c"]
    assert lines[-2:] == ["제십일장 10", "一 d"]


def test_numbers_beyond_their_style_are_digits_with_a_warning():
    info = [numbering(["^1."], [8]), para_shape(2, 0, 1)]
    result = read(*(para("x") for _ in range(15)), docinfo=info)
    assert result["markdown"].split("\n\n")[-2:] == ["하. x", "15. x"]
    assert any("digits" in warning for warning in result["warnings"])


def test_outline_levels_and_styles_become_headings():
    outline = numbering(["^1.", "^2."], [0, 8])
    info = [outline, para_shape(), para_shape(1, 0), para_shape(1, 1), style("바탕글"), style("개요 3"),
            style("제목")]
    result = read(para(section_definition(outline=1), "추진 배경", shape=1), para("현황", shape=2),
                  para("양식 제목", style=2), para("셋째 수준", style=1), para("가" * 200, shape=1),
                  para(grid(["표 안", "개요"])), para(table([cell(0, 0, para("칸", shape=1)), cell(0, 1, para("x"))],
                                                          columns=2)), docinfo=info)
    blocks = result["markdown"].split("\n\n")
    assert blocks[:5] == ["# 1. 추진 배경", "## 가. 현황", "# 양식 제목", "### 셋째 수준", "2. " + "가" * 200]
    assert "| 3. 칸 | x |" in blocks[-1]


# --- information -------------------------------------------------------------------------------------------

def test_title_author_and_date_come_from_the_summary():
    def ticks(seconds: int) -> int:
        return (seconds + 11_644_473_600) * 10_000_000

    content = hwp([para("본문")], extra={
        "\x05HwpSummaryInformation": summary("보도 자료", "홍길동", ticks(1_200_000_000), ticks(1_700_000_000)),
        "PrvText": "다른 글".encode("utf-16-le")})
    result = parse_hwp5(content)
    assert (result["title"], result["authors"], result["published_at"]) == (
        "보도 자료", ["홍길동"], "2023-11-14T22:13:20Z")       # last saved, not the template's creation
    assert result["markdown"] == "본문"
    template = hwp([para("본문")], extra={"\x05HwpSummaryInformation": summary("3", created=ticks(1_700_000_000))})
    result = parse_hwp5(template)
    assert (result["title"], result["published_at"]) == ("", "2023-11-14T22:13:20Z")


@pytest.mark.parametrize("data", [b"", b"\xfe\xff" + b"\xff" * 100, b"\xfe\xff" + b"\0" * 42 + struct.pack("<I", 48)
                                  + struct.pack("<II", 1 << 31, 0xFFFFFFFF)])
def test_damaged_summary_does_not_stop_the_text(data):
    content = hwp([para("본문")], extra={"\x05HwpSummaryInformation": data})
    assert parse_hwp5(content)["markdown"] == "본문"


# --- refusals ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("flags,token", [(1 | 2, "hwp_encrypted"), (1 | 4, "hwp_distribution_locked"),
                                         (1 | 16, "hwp_encrypted"), (1 | 256, "hwp_encrypted"),
                                         (1 | 1024, "hwp_encrypted")])
def test_locked_documents_are_refused(flags, token):
    error = refused(hwp([para("비밀")], flags=flags))
    assert str(error).startswith(token) and error.code == "encrypted_document"


@pytest.mark.parametrize("content,token", [
    (b"HWP Document File V3.00 \x1a\x01\x02\x03\x04\x05" + b"\0" * 200, "hwp3_unsupported"),
    (b"%PDF-1.7", "hwp_unsupported_format"), (b"PK\x03\x04" + b"\0" * 100, "hwp_unsupported_format"),
    (compound({"WordDocument": b"x" * 100}), "hwp_unsupported_format"),
    (compound({"FileHeader": b"not hangul".ljust(256, b"\0")}), "hwp_unsupported_format"),
    (compound({"FileHeader": file_header(version=0x04000000)}), "hwp_unsupported_format"),
])
def test_other_formats_are_refused(content, token):
    error = refused(content)
    assert str(error).startswith(token) and error.code == "unsupported_format"


def test_a_document_without_text_is_no_success():
    assert refused(hwp([para(shape_object(85))])).code == "empty"


# --- damage and limits ---------------------------------------------------------------------------------------

def test_missing_and_truncated_streams():
    assert "missing" in str(refused(hwp([para("a")], declared_sections=2)))
    whole = deflate(records([para("가나다라" * 100)]))
    assert "truncated" in str(refused(hwp([], raw_sections=[whole[:-4]])))
    assert "DEFLATE" in str(refused(hwp([], raw_sections=[b"\xff" * 64])))


@pytest.mark.parametrize("stream", [
    b"\x42",                                                     # half a record header
    struct.pack("<I", 66 | 500 << 20) + b"short",                # size beyond the stream
    struct.pack("<II", 66 | 0xFFF << 20, 0xFFFFFFF0),            # extended size beyond the stream
    struct.pack("<I", 66 | 0xFFF << 20),                         # extended size missing
    records([R(66, b"\0" * 4)]),                                 # paragraph header too short
    records([R(66, b"\0" * 22, [R(67, b"abc")])]),               # odd text length
    records([R(66, b"\0" * 22, [R(67, struct.pack("<H", 11) + b"\0" * 4)])]),   # control cut off
    records([R(67, b"ab")]),                                     # no paragraph at the start
])
def test_wrong_record_sizes(stream):
    assert str(refused(hwp([], raw_sections=[deflate(stream)]))).startswith("hwp_damaged")


def test_broken_controls_are_damage_not_crashes():
    for control in (Ctrl("tbl "), Ctrl("atno"), Ctrl("%hlk", code=3), Ctrl("tdut", b"\xff\xff", code=23),
                    table([[R(72, b"\0" * 8), para("x")]])):
        assert str(refused(hwp([para("a", control)]))).startswith("hwp_damaged")


def test_deflate_bomb_is_stopped():
    bomb = deflate(b"\0" * (200 * 1024 * 1024))
    started = time.monotonic()
    error = refused(hwp([], raw_sections=[bomb]))
    assert error.code == "parser_limit" and time.monotonic() - started < 10


def test_record_and_nesting_limits():
    many = struct.pack("<I", 68) * 1_300_000
    assert refused(hwp([], raw_sections=[deflate(many)])).code == "parser_limit"
    deep = para("바닥")
    for _ in range(60):
        deep = para(table([cell(0, 0, deep)]))
    assert refused(hwp([deep])).code == "parser_limit"


def test_reasonably_deep_nesting_is_read():
    deep = para("바닥")
    for _ in range(20):
        deep = para(table([cell(0, 0, deep)]))
    assert read(deep)["markdown"] == "바닥"


def test_output_limit():
    assert refused(hwp([para("가" * 1_000_000), para("나" * 1_100_000)])).code == "parser_limit"


def test_hundred_thousand_paragraphs_within_time_and_memory():
    content = hwp([para(f"{index}번째 문단") for index in range(100_000)])
    started = time.monotonic()
    result = parse_hwp5(content)
    elapsed = time.monotonic() - started
    assert result["markdown"].count("\n\n") == 99_999 and result["markdown"].endswith("99999번째 문단")
    assert elapsed < 20


def test_memory_stays_proportionate():
    content = hwp([para(f"{index}번째 문단") for index in range(10_000)])
    tracemalloc.start()
    parse_hwp5(content)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 50 * 1024 * 1024          # a tenth of the allowance for a tenth of 100,000 paragraphs


def _patched(content: bytes, offset: int, value: int) -> bytes:
    return content[:offset] + struct.pack("<I", value) + content[offset + 4:]


@pytest.mark.parametrize("offset", [44, 48, 64, 68, 72])
@pytest.mark.parametrize("value", [1, 1_000_000, 0x7FFFFFFF, 0xFFFFFFF0])
def test_forged_container_header_fields(offset, value):
    content = hwp([para("본문" * 3000)], flags=0)
    started = time.monotonic()
    try:
        assert "본문" in parse_hwp5(_patched(content, offset, value))["markdown"]
    except DocumentParseError:
        pass
    assert time.monotonic() - started < 5


def test_cyclic_sector_chains():
    content = hwp([para("본문" * 3000)], flags=0)
    fat_sector = struct.unpack_from("<I", content, 76)[0]
    start = 512 * (fat_sector + 1)
    count = fat_sector
    for target in (0, 1):
        looped = content[:start] + struct.pack(f"<{count}I", *[target] * count) + content[start + 4 * count:]
        started = time.monotonic()
        assert str(refused(looped)).startswith("hwp_")
        assert time.monotonic() - started < 5


def test_random_damage_never_escapes_as_another_exception():
    import random
    generator = random.Random(5)
    sample = hwp([para("앞 ", grid(["가", "1"]), note("fn  ", para("주")), textbox(para("상자")))], flags=0)
    for _ in range(600):
        data = bytearray(sample)
        for _ in range(generator.randint(1, 12)):
            data[generator.randrange(len(data))] = generator.randrange(256)
        if generator.random() < 0.2:
            del data[generator.randrange(len(data)):]
        try:
            parse_hwp5(bytes(data))
        except DocumentParseError:
            pass


def test_short_input_is_never_taken_for_a_file_name(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert refused(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1").code == "unsupported_format"
    with pytest.raises(DocumentParseError):
        parse_hwp5(b"")
    assert hwp5.MAX_INPUT_BYTES == 64 * 1024 * 1024
