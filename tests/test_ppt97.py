"""PowerPoint 97-2003: the exact text of written presentations, and refusal instead of damage."""

import random
import struct
import time

import pytest

from local_crawler import ppt97
from local_crawler.document_base import DocumentParseError
from local_crawler.ole_file import OleFile
from local_crawler.ppt97 import parse_ppt
from office97_writer import (BULLET, INHERIT, NO_BULLET, box, group, ole, ppt, record, shape, slide, summary, text_records)

TITLE, BODY, NOTES, OTHER = 0, 1, 2, 4


def text(content: bytes) -> str:
    return parse_ppt(content)["markdown"]


def refused(content: bytes) -> tuple[str, str]:
    with pytest.raises(DocumentParseError) as caught:
        parse_ppt(content)
    return caught.value.code, str(caught.value).split(":")[0]


def title(value: str, number: int = 100, top: int = 100) -> bytes:
    return box(number, text_records(value, TITLE), (top, 0, 5000, top + 300), holder=13)


def note(value: str, extra: list[bytes] = ()) -> bytes:
    return slide([box(1, [], holder=11), box(2, text_records(value, NOTES), holder=12), *extra], kind=0x03F0)


def string(value: str, instance: int = 0) -> bytes:
    return record(0x0FBA, value.encode("utf-16-le"), instance)


def number(value: int) -> bytes:
    return struct.pack("<I", value)


# -- slides --------------------------------------------------------------------------------------------------------------

def test_slides_in_order_with_title_first_and_text_by_position():
    first = slide([box(1, text_records("오른쪽", OTHER), (1000, 3000, 5000, 1500)), box(2, text_records("왼쪽", OTHER), (1050, 100, 2000, 1500)),
                   box(3, text_records("위", OTHER), (500, 100, 2000, 700)), title("사업 계획", top=3000)])
    second = slide([box(1, text_records("제목 없는 쪽 3.14%\x0b둘째 줄", OTHER, wide=True))])
    page = parse_ppt(ppt([first, second], extra={"\x05SummaryInformation": summary("발표 자료", "홍길동", 131000000000000000)}))
    assert page["markdown"] == "## Slide 1: 사업 계획\n\n위\n\n왼쪽\n\n오른쪽\n\n## Slide 2\n\n제목 없는 쪽 3.14%  \n둘째 줄"
    assert (page["title"], page["authors"], page["created_at"]) == ("발표 자료", ["홍길동"], "2016-02-15T08:53:20Z")
    assert page["slide_count"] == 2 and page["quality"]["status"] == "extracted"


def test_title_falls_back_to_the_first_slide():
    page = parse_ppt(ppt([slide([title("진짜 제목")])], extra={"\x05SummaryInformation": summary("PowerPoint 프레젠테이션")}))
    assert (page["title"], page["title_provenance"]) == ("진짜 제목", "PowerPoint slide title")


def test_levels_bullets_and_plain_paragraphs():
    value = "하나\r하나의 하나\r둘\r글머리 없음\r셋\r"
    paras = [(3, 0, BULLET), (7, 1, BULLET), (2, 0, BULLET), (7, 0, NO_BULLET), (3, 0, BULLET)]
    body = box(1, text_records(value, BODY, paras=paras), holder=14)
    assert text(ppt([slide([body])])) == "## Slide 1\n\n- 하나\n  - 하나의 하나\n- 둘\n\n글머리 없음\n\n- 셋"


def test_tab_stops_do_not_shift_the_next_run():
    tabs = struct.pack("<I", 1 | 1 << 20) + struct.pack("<2H", 1, 2) + bytes(8)
    value = text_records("하나\r둘", BODY, paras=[(3, 0, tabs), (2, 1, BULLET)])
    assert text(ppt([slide([box(1, value)])])) == "## Slide 1\n\n- 하나\n  - 둘"


def master_style(kind: int, *levels: bytes) -> bytes:
    body = b"".join((struct.pack("<H", at) if kind >= 5 else b"") + value + INHERIT for at, value in enumerate(levels))
    return record(0x0FA3, struct.pack("<H", len(levels)) + body, kind)


def test_bullets_come_from_the_master():
    main = record(0x03F8, [record(0x03EF, bytes(24), 0, 2), master_style(BODY, BULLET, NO_BULLET)])
    title_master = slide([], master=1024)
    environment = record(0x03F2, [master_style(OTHER, BULLET)])
    paras = [(3, 0, INHERIT), (3, 1, INHERIT)]
    shapes = [box(1, text_records("가가\r나나", BODY, paras=paras), holder=14),
              box(2, text_records("다다\r라라", 7, paras=paras), (200, 0, 100, 300)), box(3, text_records("마", OTHER), (400, 0, 100, 500))]
    content = ppt([slide(shapes, master=1024), slide(shapes[:1], master=1025), slide(shapes[:1])], masters=[main, title_master],
                  document=[environment])
    assert text(content) == ("## Slide 1\n\n- 가가\n\n나나\n\n- 다다\n\n라라\n\n- 마\n\n## Slide 2\n\n- 가가\n\n나나\n\n## Slide 3\n\n가가\n\n나나")


def scheme(kind: int, first: int = 1) -> bytes:
    """A StyleTextProp9 entry with an automatic number."""
    return struct.pack("<I3H", 1 << 24 | 1 << 25, 1, kind, first) + bytes(8)


def test_automatic_numbers():
    value = "하나\r둘\r둘의 하나\r셋\r글"
    paras = [(3, 0, BULLET), (2, 0, BULLET), (6, 1, BULLET), (2, 0, BULLET), (2, 0, BULLET)]
    extension = [struct.pack("<IH", 0x3C00, at << 10) for at in (0, 1, 0, 2)]
    chars = [(5, extension[0]), (6, extension[1]), (2, extension[2]), (2, extension[3])]
    entries = [b""] * 34
    entries[0], entries[1], entries[16], entries[18] = scheme(3, 4), scheme(8), scheme(3, 4), bytes(12)
    data = b"".join(entry or bytes(12) for entry in entries[:19])
    tags = record(0x1388, [record(0x138A, [string("___PPT9"), record(0x138B, record(0x0FAC, data))])])
    shapes = [box(1, text_records(value, BODY, paras=paras, chars=chars), client=[tags])]
    assert text(ppt([slide(shapes)])) == "## Slide 1\n\n4. 하나\n5. 둘\n   - (a) 둘의 하나\n6. 셋\n\n- 글"


def test_outline_text_and_its_numbers():
    outline = [*text_records("개요 제목", TITLE), *text_records("본문 하나\r본문 둘", BODY, paras=[(11, 0, BULLET)]), *text_records("쓰이지 않음", OTHER)]
    listed = record(0x138B, record(0x0FAE, [record(0x0FAF, struct.pack("<2I", 256, 1), 1), record(0x0FAC, scheme(3))]))
    tags = record(0x07D0, [record(0x1388, [record(0x138A, [string("___PPT9"), listed])])])
    shapes = [box(1, [record(0x0F9E, number(0))], holder=13), box(2, [record(0x0F9E, number(1))], (500, 0, 9, 600), holder=14),
              box(3, [record(0x0F9E, number(77))])]
    page = parse_ppt(ppt([slide(shapes)], outlines={0: outline}, document=[tags]))
    assert page["markdown"] == "## Slide 1: 개요 제목\n\n1. 본문 하나\n2. 본문 둘"
    assert page["quality"]["unsupported_elements"] == {"outline_text": 1}


def test_notes_and_hidden_slides():
    pages = [slide([title("보임")], notes=512), slide([title("숨김")], hidden=True, notes=513), slide([title("끝")])]
    page = parse_ppt(ppt(pages, notes=[note("말할 내용 1,000", [box(3, text_records("9", OTHER), holder=8)]), note("숨은 말")]))
    assert page["markdown"] == "## Slide 1: 보임\n\nNotes:\n\n말할 내용 1,000\n\n## Slide 3: 끝"
    assert page["quality"]["unsupported_elements"] == {"hidden_slide": 1}
    assert "1 hidden slide(s) were left out." in page["warnings"]


def test_running_elements_and_fields():
    field = record(0x0FD8, number(3))
    alone = record(0x0FD8, number(0))
    shapes = [box(1, [*text_records("쪽 (*)", OTHER), field]), box(2, [*text_records("*", OTHER), alone], (300, 0, 9, 400)),
              box(3, text_records("2024 바닥글", OTHER), (500, 0, 9, 600), holder=9),
              box(4, [*text_records("날짜 *", OTHER), record(0x0FF7, struct.pack("<I4B", 3, 0, 0, 0, 0))], (700, 0, 9, 800))]
    page = parse_ppt(ppt([slide(shapes)], first_number=7))
    assert page["markdown"] == "## Slide 7\n\n쪽 (7)\n\n날짜"
    assert page["quality"]["unsupported_elements"] == {"field_without_result": 1, "footer": 2}


def grid(rows: list[list[tuple[str, int, int]]], *, table: bool, lines: bool = True) -> bytes:
    """A table as shapes of 1000 x 300 units: (text, rows, columns) for each cell that starts in a row."""
    shapes, taken, place = [], set(), 10
    for top, row in enumerate(rows):
        left = 0
        for value, height, width in row:
            while (top, left) in taken:
                left += 1
            taken |= {(top + y, left + x) for y in range(height) for x in range(width)}
            shapes.append(box(place, text_records(value, OTHER) if value else [], child=True,
                              place=(top * 300, left * 1000, (left + width) * 1000, (top + height) * 300)))
            left, place = left + width, place + 1
    if lines:
        shapes.append(box(99, [], (0, 0, 3000, 0), child=True, kind=20))
    return group(9, shapes[::-1], (500, 0, 3000, 1400), table=table)


def test_tables_with_merged_cells():
    rows = [[("구분", 2, 1), ("예산", 1, 2)], [("2023", 1, 1), ("2024", 1, 1)], [("합계", 1, 1), ("1,234", 1, 1), ("", 1, 1)]]
    expected = ('<table>\n<tr><td rowspan="2">구분</td><td colspan="2">예산</td></tr>\n<tr><td>2023</td><td>2024</td></tr>\n'
                "<tr><td>합계</td><td>1,234</td><td></td></tr>\n</table>")
    assert text(ppt([slide([title("표"), grid(rows, table=True)])])) == f"## Slide 1: 표\n\n{expected}"


def test_an_unmarked_group_is_a_table_only_when_it_fills_a_grid():
    full = [[("가", 1, 1), ("1", 1, 1)], [("나", 1, 1), ("2", 1, 1)]]
    assert text(ppt([slide([grid(full, table=False)])])) == "## Slide 1\n\n|  |  |\n| --- | --- |\n| 가 | 1 |\n| 나 | 2 |"
    loose = [[("가", 1, 1), ("1", 1, 1)], [("나", 1, 1)], [("다", 1, 1), ("3", 1, 1)]]
    assert text(ppt([slide([grid(loose, table=False)])])) == "## Slide 1\n\n가\n\n1\n\n나\n\n다\n\n3"


def test_groups_stay_together():
    inner = group(5, [box(6, text_records("묶음 아래", OTHER), (900, 0, 9, 999), child=True),
                      box(7, text_records("묶음 위", OTHER), (0, 0, 9, 99), child=True)], (100, 0, 500, 2000))
    after = box(8, text_records("다음", OTHER), (600, 3000, 4000, 700))
    assert text(ppt([slide([after, inner])])) == "## Slide 1\n\n묶음 위\n\n묶음 아래\n\n다음"


def test_links_objects_pictures_and_comments():
    def action(link: int, instance: int = 0) -> bytes:
        return record(0x0FF2, [record(0x0FF3, struct.pack("<2I8B", 0, link, 4, 0, 0, 0, 8, 0, 0, 0))], instance)

    def address(key: int, target: str) -> bytes:
        return record(0x0FD7, [record(0x0FD3, number(key)), string("이름"), string(target, 1)])

    def thing(key: int, name: str) -> bytes:
        return record(0x0FCC, [record(0x0FC3, struct.pack("<6I", 1, 0, key, 0, 0, 0), 0, 1), string(name, 2)])

    objects = record(0x0409, [record(0x040A, number(9)), address(1, "https://example.org/a"), address(2, "file:///c:/x"),
                              thing(5, "Equation.3"), thing(6, "MSGraph.Chart.8"), thing(7, "Excel.Sheet.8")])
    linked = [*text_records("앞 누리집 뒤", OTHER), action(1), record(0x0FDF, struct.pack("<2i", 2, 5)), action(2),
              record(0x0FDF, struct.pack("<2i", 6, 7))]
    shapes = [box(1, linked), box(2, text_records("단추", OTHER), (300, 0, 9, 400), client=[action(1)]),
              *(box(10 + key, [], (500, 0, 9, 600), client=[record(0x0BC1, number(key))]) for key in (5, 6, 7, 8)),
              box(20, [], (700, 0, 9, 800), values={0x104: 1}), box(21, [], (700, 0, 9, 800), kind=20), box(22, [], (700, 0, 9, 800)),
              box(23, text_records("숨은 도형", OTHER), values={0x3BF: 0x20002}), box(24, text_records("지운 도형", OTHER), flags=0xA08),
              box(25, [], (900, 0, 9, 999), values={0xC0: "글맵시\0".encode("utf-16-le")})]
    remark = record(0x1388, [record(0x138A, [string("___PPT10"), record(0x138B, record(0x2EE0, [string("의견")]))])])
    page = parse_ppt(ppt([slide(shapes, extra=[remark])], document=[objects]))
    assert page["markdown"] == ("## Slide 1\n\n앞 [누리집](https://example.org/a) 뒤\n\n[단추](https://example.org/a)\n\n글맵시")
    assert page["links"] == ["https://example.org/a"]
    assert page["quality"]["unsupported_elements"] == {"chart": 1, "comment": 1, "drawing": 1, "embedded_object": 1, "equation": 1,
                                                       "image": 1, "media": 1}


def test_symbol_fonts():
    faces = record(0x03F2, [record(0x07D5, [record(0x0FB7, name.encode("utf-16-le").ljust(68, b"\0"), at)
                                            for at, name in enumerate(("굴림", "Wingdings"))])])
    chars = [(1, struct.pack("<IH", 1 << 23, 1)), (4, struct.pack("<IH", 1 << 16, 0))]
    shapes = [box(1, text_records("\uf0e0 \uf0e0", OTHER, paras=[(5, 0, INHERIT)], chars=chars))]
    page = parse_ppt(ppt([slide(shapes)], document=[faces]))
    assert page["markdown"] == "## Slide 1\n\n→ \uf0e0" and page["quality"]["unsupported_elements"] == {"symbol": 1}


# -- where the slides lie ------------------------------------------------------------------------------------------------

def test_later_edits_win_and_the_last_edit_is_found_without_its_pointer():
    pages = [slide([title("옛 제목")]), slide([title("그대로")])]
    edits = [{2: slide([title("고친 제목")])}, {2: slide([title("다시 고친 제목")])}]
    expected = "## Slide 1: 다시 고친 제목\n\n## Slide 2: 그대로"
    assert text(ppt(pages, edits=edits)) == expected
    assert text(ppt(pages, edits=edits, user=False)) == expected


def test_a_cycle_of_edits_ends():
    content = ppt([slide([title("한 번")])])
    once = ppt([slide([title("한 번")])], previous=1)
    assert text(content) == text(once) == "## Slide 1: 한 번"
    last, = struct.unpack_from("<I", OleFile(content).read("Current User"), 16)
    assert text(ppt([slide([title("한 번")])], previous=last)) == "## Slide 1: 한 번"


def test_a_missing_slide_is_counted():
    page = parse_ppt(ppt([slide([title("있음")]), record(0x03F0, b"")]))
    assert page["markdown"] == "## Slide 1: 있음" and page["quality"]["unsupported_elements"] == {"damaged_slide": 1}


def test_the_97_part_of_a_file_for_two_versions():
    content = ppt([slide([title("97판")])], folder="PP97_DUALSTORAGE/", extra={"PP40": bytes(8)})
    assert text(content) == "## Slide 1: 97판"


@pytest.mark.parametrize("content, code, token", [
    (b"PK\x03\x04....ppt/presentation.xml", "unsupported_format", "ppt_is_pptx"),
    (ole({"WordDocument": bytes(10)}), "unsupported_format", "ppt_is_doc"),
    (ole({"PP40": bytes(10)}), "unsupported_format", "ppt_is_ppt95"),
    (ole({"PowerPoint Document": bytes(100)}), "unsupported_format", "ppt_damaged"),
    (ppt([slide([title("비밀")])], token=0xF3D1C4DF), "encrypted_document", "ppt_encrypted"),
    (ppt([]), "empty", "ppt_no_slides"),
    (ppt([slide([title("숨김")], hidden=True)]), "empty", "ppt_no_slides"),
], ids=lambda value: value if isinstance(value, str) else "file")
def test_refusals_name_their_reason(content, code, token):
    assert refused(content) == (code, token)


# -- damage and size -----------------------------------------------------------------------------------------------------

def test_depth_and_record_limits(monkeypatch):
    deep = shape(1)
    for _ in range(3000):
        deep = record(0xF003, shape(1) + deep, version=0xF)
    assert refused(ppt([slide([deep])])) == ("parser_limit", "office_shape_depth")
    monkeypatch.setattr(ppt97, "MAX_PRESENTATION_RECORDS", 50)
    assert refused(ppt([slide([title(str(at), at) for at in range(50)])])) == ("parser_limit", "office_record_limit")
    monkeypatch.undo()
    monkeypatch.setattr(ppt97, "MAX_SLIDES", 2)
    assert refused(ppt([slide([title("쪽")])] * 3)) == ("parser_limit", "ppt_slide_limit")


def rich() -> bytes:
    rows = [[("구분", 2, 1), ("예산", 1, 2)], [("2023", 1, 1), ("2024", 1, 1)]]
    tags = record(0x1388, [record(0x138A, [string("___PPT9"), record(0x138B, record(0x0FAC, scheme(3)))])])
    main = record(0x03F8, [record(0x03EF, bytes(24), 0, 2), master_style(BODY, BULLET, NO_BULLET), master_style(5, BULLET)])
    link = record(0x0FF2, [record(0x0FF3, struct.pack("<2I8B", 0, 1, 4, 0, 0, 0, 8, 0, 0, 0))])
    objects = record(0x0409, [record(0x0FD7, [record(0x0FD3, number(1)), string("https://example.org", 1)])])
    body = box(2, [*text_records("하나\r둘", BODY, paras=[(5, 0, BULLET)]), link, record(0x0FDF, struct.pack("<2i", 0, 2))], client=[tags])
    first = slide([title("제목"), body, grid(rows, table=True)], master=1024, notes=512)
    outline = [*text_records("개요", TITLE)]
    second = slide([box(1, [record(0x0F9E, number(0))], holder=13)], master=1024)
    return ppt([first, second], outlines={1: outline}, notes=[note("말")], masters=[main], document=[objects],
               edits=[{3: second}], extra={"\x05SummaryInformation": summary("제목", "글쓴이")})


def survives(content: bytes) -> bool:
    try:
        parse_ppt(content)
        return True
    except DocumentParseError:
        return False


def test_random_length_fields_are_survived():
    content, chance, started = rich(), random.Random(97), time.process_time()
    assert "말" in text(content) and "## Slide 2: 개요" in text(content)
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


def test_300_slides_are_read_quickly():
    pages = [slide([title(f"쪽 {at}"), *(box(at, text_records(f"글 {at}", OTHER)) for at in range(20))]) for at in range(300)]
    started = time.process_time()
    assert text(ppt(pages)).count("## Slide") == 300
    assert time.process_time() - started < 15
