"""Lines with boxes to Markdown, without a picture or an OCR package."""

import pytest

from local_crawler.document_base import DocumentParseError
from local_crawler import ocr_layout
from local_crawler.ocr_layout import Item, page_blocks, reading_order, rows, table_block


def page_markdown(items):
    return ocr_layout.page_markdown(page_blocks(items))


def line(text, x, y, width=None, size=20):
    return Item(text, x, y, x + (width or len(text) * size), y + size * 1.5, size=size)


def column(name, x, count=6, width=400, start=100):
    return [line(f"{name}{i} " + "가" * 15, x, start + i * 40, width) for i in range(count)]


def test_lines_of_a_paragraph_stay_together_and_keep_their_printed_ends():
    text = page_markdown([line("국가는 균형 있는 국민경제의 성장", 0, 0, 600), line("및 안정을 유지한다.", 0, 40, 300),
                          line("새 문단은 이렇게 시작한다", 0, 80, 600)])
    assert text == "국가는 균형 있는 국민경제의 성장\n및 안정을 유지한다.\n\n새 문단은 이렇게 시작한다"


def test_columns_are_read_one_after_the_other_below_a_title_that_crosses_them():
    items = [line("두 단에 걸친 제목", 200, 0, 600, size=36), *column("오", 500), *column("왼", 0)]
    text = page_markdown(items)
    assert text.startswith("# 두 단에 걸친 제목")
    assert text.index("왼5") < text.index("오0")


def test_columns_above_and_below_a_crossing_line_are_not_mixed():
    items = [*column("가", 0), *column("나", 500), line("가운데를 지나는 줄" * 3, 0, 360, 900),
             *column("다", 0, start=420), *column("라", 500, start=420)]
    text = page_markdown(items)
    assert [text.index(name) for name in ("가5", "나0", "가운데", "다5", "라0")] == sorted(
        text.index(name) for name in ("가5", "나0", "가운데", "다5", "라0"))


def test_short_entries_side_by_side_are_rows_not_columns():
    items = [item for i in range(8) for item in (line(f"항목{i}", 0, i * 40), line(f"{i},000", 600, i * 40))]
    assert page_markdown(items).splitlines()[0] == "항목0 0,000"
    assert len(reading_order(items, 20)) == 1


def test_a_slightly_bent_line_is_one_row_and_the_next_line_is_not():
    bent = [line(str(i), i * 60, 100 + i * 4) for i in range(6)]
    assert [len(row) for row in rows([*bent, line("다음", 0, 142)])] == [6, 1]


@pytest.mark.parametrize("printed, written", [
    ("• 첫째 항목", "- 첫째 항목"), ("- 둘째 항목", "- 둘째 항목"), ("○ 추진 배경", "- ○ 추진 배경"), ("□ 개요", "- □ 개요"),
    ("※ 비고", "- ※ 비고"), ("1. 목적", "1. 목적"), ("2024. 3. 1. 시행", "2024\\. 3. 1. 시행"), ("# 3번", "\\# 3번"),
    ("<b>굵게</b>", "\\<b>굵게\\</b>"), ("<표 1> 예산", "<표 1> 예산"), ("-5.2도", "-5.2도"), ("*표시", "*표시"),
])
def test_marks_become_markdown_only_where_they_are_marks(printed, written):
    assert page_markdown([line(printed, 0, 0)]) == written


def test_a_table_stands_between_the_text_around_it_and_keeps_merged_cells():
    block = table_block([(0, 0, 1, 2), (1, 0, 1, 1), (1, 1, 1, 1)],
                        [[line("합계|총", 0, 0)], [], [line("1,234", 0, 0), line("(56.7%)", 0, 40)]])
    assert block == ('<table>\n<tr><td colspan="2">합계|총</td></tr>\n<tr><td></td><td>1,234<br/>(56.7%)</td></tr>\n</table>')
    text = page_markdown([line("뒤", 0, 500), Item("", 0, 100, 900, 400, block), line("앞", 0, 0)])
    assert text == f"앞\n\n{block}\n\n뒤"


def test_rows_printed_without_rules_are_rows():
    names, numbers = ("병역판정검사 규정", "운영 규정", "복제 규정"), ("15", "16", "17")
    cells = [(0, 0, 1, 1), (0, 1, 1, 1), (0, 2, 1, 1), (1, 0, 2, 1), (1, 1, 2, 1), (1, 2, 2, 1)]
    texts = [[line("국", 0, 0)], [line("연번", 100, 0)], [line("제목", 200, 0)], [line("자원국", 0, 115)],
             [line(number, 100, 100 + 40 * i) for i, number in enumerate(numbers)],
             [line(name, 200, 103 + 40 * i) for i, name in enumerate(names)]]
    block = table_block(cells, texts)
    assert '<td rowspan="3">자원국</td><td>15</td><td>병역판정검사 규정</td></tr>' in block
    assert "<tr><td>17</td><td>복제 규정</td></tr>" in block
    # Names of two lines beside three numbers: nobody can tell which belongs to which.
    texts[5] = [line("가" * 9, 200, 100 + 21 * i) for i in range(5)]
    assert "15<br/>16<br/>17" in table_block(cells, texts)


def test_blocks_name_their_kind_and_place():
    items = [line("큰 제목", 100, 0, 400, size=40), line("본문의 첫 줄은 이렇게 길게", 0, 100, 600), line("이어진다", 0, 140, 200),
             line("- 항목", 20, 260, 100), Item("", 0, 400, 600, 700, "| 표 |")]
    assert page_blocks(items) == [("heading", (100, 0, 500, 60), "# 큰 제목"),
                                  ("paragraph", (0, 100, 600, 170), "본문의 첫 줄은 이렇게 길게\n이어진다"),
                                  ("list", (20, 260, 120, 290), "- 항목"), ("table", (0, 400, 600, 700), "| 표 |")]


def test_nothing_is_nothing_and_a_flood_is_refused():
    assert page_markdown([]) == ""
    with pytest.raises(DocumentParseError) as caught:
        page_markdown([line("가" * 60_000, 0, i * 40) for i in range(40)])
    assert caught.value.code == "parser_limit"


def test_three_thousand_scattered_lines_are_ordered_quickly():
    import random
    import time
    pick = random.Random(1)
    items = [line("가나다", pick.randint(0, 4000), pick.randint(0, 5000)) for _ in range(3000)]
    start = time.process_time()
    assert page_markdown(items).count("가나다") == 3000
    assert time.process_time() - start < 10
