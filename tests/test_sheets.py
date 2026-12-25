"""Spreadsheets and CSV: every file is built here, so every expected value is known."""
from __future__ import annotations

import datetime as dt
from html import unescape
import io
import random
import re
import struct
import zipfile

import openpyxl
import pytest
import xlsxwriter

from local_crawler import sheets
from local_crawler.document_base import DocumentParseError
from local_crawler.sheets import display, parse_csv, parse_workbook


def _book(build) -> bytes:
    workbook = openpyxl.Workbook()
    build(workbook, workbook.active)
    stream = io.BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _zip(parts: dict) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return stream.getvalue()


def _pipe_rows(markdown: str) -> list[list[str]]:
    rows = [line for line in markdown.splitlines() if line.startswith("| ") and set(line) - set("|- ")]
    return [[cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]] for line in rows]


def _code(content: bytes, parse=parse_workbook) -> str:
    with pytest.raises(DocumentParseError) as caught:
        parse(content)
    return caught.value.code


@pytest.mark.parametrize("value, code, expected", [
    (0.1 + 0.2, "General", "0.3"), (1234567890123, "General", "1234567890123"), (1e-7, "General", "0.0000001"),
    (-2.5, "General", "-2.5"), (0.25, "0%", "25%"), (0.12345, "0.0%", "12.3%"), (2.675, "0.00", "2.68"),
    (1234567.5, "#,##0", "1,234,568"), (-5, "#,##0;(#,##0)", "(5)"), (-0.001, "0.00", "0.00"),
    (1234, '"₩"#,##0', "₩1,234"), (-1234, '"₩"#,##0;[Red]-"₩"#,##0', "-₩1,234"), (5, "[$€-407] #,##0.00", "€ 5.00"),
    (1234567, '#,##0,"천원"', "1,235천원"), (5, "00000", "00005"), (1234567890, "000-00-00000", "123-45-67890"),
    (0, '_-* #,##0_-;-* #,##0_-;_-* "-"_-;_-@_-', " - "), (12345, "0.00E+00", "1.23E+04"), (2.5, "# ?/?", "2 1/2"),
    (45356, "yyyy-mm-dd", "2024-03-05"), (45356, 'yyyy"년" m"월" d"일" aaaa', "2024년 3월 5일 화요일"),
    (45356.5 + 1 / 86400, "yyyy-mm-dd h:mm:ss", "2024-03-05 12:00:01"), (0.75, "h:mm AM/PM", "6:00 PM"),
    (0.75, "[$-412]AM/PM h:mm", "오후 6:00"), (1.5, "[h]:mm", "36:00"), (45356, "d-mmm-yy", "5-Mar-24"),
    (60, "yyyy-mm-dd", "1900-02-29"), (61, "yyyy-mm-dd", "1900-03-01"), (5, '[<10]"작음";"큼"', "작음"),
])
def test_number_formats(value, code, expected):
    assert display(float(value), code) == expected


def test_text_and_1904_dates():
    assert display("007", "General") == "007"
    assert display("a", '@" 씨"') == "a 씨"
    assert display(0.0, "yyyy-mm-dd", True) == "1904-01-01"


def test_xlsx_shows_what_a_person_sees():
    def build(workbook, sheet):
        sheet.title = "통계"
        sheet.append(["항목", "비율", "금액", "날짜"])
        sheet.append([0.1 + 0.2, 0.25, 1234567, dt.date(2024, 3, 5)])
        sheet["B2"].number_format = "0.0%"
        sheet["C2"].number_format = '#,##0"원"'
        sheet.append([1234567890123, "001-02", True, "#DIV/0!"])
        sheet.append(["=1+1", "007", False, "끝"])
        workbook.create_sheet("둘째").append(["x", "y"])
    result = parse_workbook(_book(build))
    assert _pipe_rows(result["markdown"]) == [
        ["항목", "비율", "금액", "날짜"], ["0.3", "25.0%", "1,234,567원", "2024-03-05"],
        ["1234567890123", "001-02", "TRUE", "#DIV/0!"], ["", "007", "FALSE", "끝"], ["x", "y"]]
    assert result["markdown"].index("## 통계") < result["markdown"].index("## 둘째")
    assert result["quality"]["unsupported_elements"] == {"formula_without_value": 1}
    assert result["engine"] == "xlsx" and result["full_text"]


def test_hidden_content_is_never_shown():
    def build(workbook, sheet):
        for row in (["a", "b", "c"], ["1", "secretrow", "2"], ["3", "secretcolumn", "4"]):
            sheet.append(row)
        sheet.append(["5", "x", "6"])
        sheet.row_dimensions[2].hidden = True
        sheet.column_dimensions["B"].hidden = True
        for name, state in (("h", "hidden"), ("v", "veryHidden")):
            other = workbook.create_sheet(name)
            other.append(["secretsheet", "z"])
            other.sheet_state = state
    result = parse_workbook(_book(build))
    assert "secret" not in result["markdown"]
    assert result["quality"]["unsupported_elements"] == {"hidden_column": 1, "hidden_row": 1, "hidden_sheet": 2}


def test_merges_separate_tables_and_trimmed_borders():
    def build(workbook, sheet):
        sheet["C3"], sheet["E3"], sheet["C4"], sheet["D4"], sheet["E4"] = "머리", "끝", "1", "2", "3"
        sheet.merge_cells("C3:D3")
        for r, row in enumerate([["이름", "값"], ["가", 1]], 8):
            sheet.cell(r, 3, row[0])
            sheet.cell(r, 4, row[1])
    markdown = parse_workbook(_book(build))["markdown"]
    assert '<td colspan="2">머리</td><td>끝</td>' in markdown
    assert "| 이름 | 값 |\n| --- | --- |\n| 가 | 1 |" in markdown


def test_side_by_side_tables_and_comments():
    stream = io.BytesIO()
    workbook = xlsxwriter.Workbook(stream)
    sheet = workbook.add_worksheet()
    sheet.write_column("A1", ["a", "1", "2", "3"])
    sheet.write_column("B1", ["b", "1", "2", "3"])
    sheet.write_column("E6", ["e", "9"])
    sheet.write_column("F6", ["f", "9"])
    sheet.write_comment("A1", "주석입니다")
    workbook.close()
    markdown = parse_workbook(stream.getvalue())["markdown"]
    assert "| a | b |" in markdown and "| e | f |" in markdown
    assert "- A1: 주석입니다" in markdown


def test_500_random_tables_round_trip():
    generator = random.Random(7)
    alphabet = "abc 가나다 |\\<>&*_#-0123456789é中"

    def value():
        kind = generator.randrange(4)
        if kind == 0:
            return generator.randint(-10**14, 10**14)
        if kind == 1:
            return round(generator.uniform(-1e6, 1e6), generator.randrange(7))
        if kind == 2:
            return generator.random() < 0.5
        return "t" + "".join(generator.choices(alphabet, k=generator.randrange(12))) + "z"

    tables = [[[value() for _ in range(width)] for _ in range(generator.randint(2, 6))]
              for width in (generator.randint(2, 6) for _ in range(500))]
    for start in range(0, 500, 100):
        def build(workbook, sheet):
            workbook.remove(sheet)
            for number, table in enumerate(tables[start:start + 100]):
                target = workbook.create_sheet(f"s{number}")
                for row in table:
                    target.append(row)
        markdown = parse_workbook(_book(build))["markdown"]
        parts = re.split(r"^## s\d+$", markdown, flags=re.MULTILINE)[1:]
        assert len(parts) == 100
        for table, part in zip(tables[start:start + 100], parts):
            def shown(item):
                if isinstance(item, bool):
                    return str(item).upper()
                if isinstance(item, str):
                    return item.replace("\\", "\\\\").replace("|", "\\|")
                text = f"{item:.15g}" if isinstance(item, float) else str(item)
                return "0" if text in ("-0", "0.0") else text
            rows = _pipe_rows(part)
            expected = [[shown(item) for item in row] for row in table]
            assert [[unescape(cell) for cell in r] for r in rows if any(r)] == expected


def test_limits_give_the_first_part_and_say_so(monkeypatch):
    monkeypatch.setattr(sheets, "MAX_CELLS", 10)

    def build(workbook, sheet):
        for number in range(20):
            sheet.append([number, number])
    result = parse_workbook(_book(build))
    assert not result["full_text"] and "30 filled cells are not included" in result["warnings"][0]
    assert "| 4 | 4 |" in result["markdown"] and "| 5 | 5 |" not in result["markdown"]


def test_character_limit_never_fails_the_workbook():
    data = ("a,b\n" + "x&y" * 10 + ",1\n") + ("z" * 1000 + ",2\n") * 3000
    result = parse_csv(data.encode())
    assert not result["full_text"] and len(result["markdown"]) <= sheets.MAX_OUTPUT_CHARS


def test_a_far_away_cell_is_cheap():
    def build(workbook, sheet):
        sheet["A1"], sheet["B1"], sheet["XFD1048576"] = "a", "b", "끝"
    markdown = parse_workbook(_book(build))["markdown"]
    assert "끝" in markdown and len(markdown) < 500


# ------------------------------------------------------------------------------------------------ ods

_NS = " ".join(f'xmlns:{p}="urn:oasis:names:tc:opendocument:xmlns:{n}:1.0"' for p, n in (
    ("office", "office"), ("table", "table"), ("text", "text"), ("style", "style")))


def _ods(body: str, styles: str = "", extra: dict | None = None) -> bytes:
    content = (f"<office:document-content {_NS}><office:automatic-styles>{styles}</office:automatic-styles>"
               f"<office:body><office:spreadsheet>{body}</office:spreadsheet></office:body></office:document-content>")
    return _zip({"mimetype": "application/vnd.oasis.opendocument.spreadsheet", "content.xml": content, **(extra or {})})


def _cell(text: str, attributes: str = 'office:value-type="string"') -> str:
    attributes = attributes.replace("'", '"')
    return f"<table:table-cell {attributes}><text:p>{text}</text:p></table:table-cell>"


def test_ods_uses_the_displayed_text_and_hides_hidden_parts():
    spaced = "a<text:s text:c='2'/>b"
    percent = "office:value-type='percentage' office:value='0.25'"
    body = ('<table:table table:name="s"><table:table-column/><table:table-column table:visibility="collapse"/>'
            '<table:table-column table:number-columns-repeated="16000"/>'
            f'<table:table-row>{_cell("이름")}{_cell("secret1")}{_cell("비율")}</table:table-row>'
            f'<table:table-row table:visibility="filter">{_cell("secret2")}</table:table-row>'
            f'<table:table-row>{_cell(spaced)}<table:table-cell/>{_cell("25.0%", percent)}'
            '<table:table-cell table:formula="of:=1"/><table:table-cell table:number-columns-repeated="16000"/>'
            '</table:table-row><table:table-row table:number-rows-repeated="1048000"><table:table-cell/>'
            '</table:table-row></table:table>'
            f'<table:table table:name="h" table:style-name="no"><table:table-row>{_cell("secret3")}'
            '</table:table-row></table:table>')
    styles = '<style:style style:name="no"><style:table-properties table:display="false"/></style:style>'
    result = parse_workbook(_ods(body, styles))
    assert _pipe_rows(result["markdown"]) == [["이름", "비율"], ["a  b", "25.0%"]]
    assert "secret" not in result["markdown"] and result["engine"] == "ods"
    assert result["quality"]["unsupported_elements"] == {
        "formula_without_value": 1, "hidden_column": 1, "hidden_row": 1, "hidden_sheet": 1}


def test_ods_repeat_counts_are_bounded_and_encryption_is_reported():
    many = "office:value-type='string' table:number-columns-repeated='999999999'"
    body = ('<table:table table:name="s"><table:table-row table:number-rows-repeated="999999999">'
            f'{_cell("v", many)}'
            '</table:table-row></table:table>')
    assert not parse_workbook(_ods(body))["full_text"]
    manifest = {"META-INF/manifest.xml": "<m><encryption-data/></m>"}
    assert _code(_ods(body, extra=manifest)) == "encrypted_document"


# ------------------------------------------------------------------------------------------------ xlsb

def _r12(kind: int, data: bytes = b"") -> bytes:
    head = bytes([kind]) if kind < 128 else bytes([kind & 0x7F | 0x80, kind >> 7])
    size, length = bytearray(), len(data)
    while True:
        size.append(length & 0x7F | (0x80 if length > 127 else 0))
        length >>= 7
        if not length:
            return head + bytes(size) + data


def _w(text: str) -> bytes:
    return struct.pack("<I", len(text)) + text.encode("utf-16-le")


def test_xlsb_values_formats_and_hidden_rows():
    rels = ('<Relationships><Relationship Id="r1" Type="x/worksheet" Target="s.bin"/><Relationship Id="r2" '
            'Type="x/styles" Target="st.bin"/><Relationship Id="r3" Type="x/sharedStrings" Target="ss.bin"/>'
            '</Relationships>')

    def row(n, flags=0):
        return _r12(0, struct.pack("<IIHBBB", n, 0, 0, 0, flags, 0))


    def cell(kind, column, style, data):
        return _r12(kind, struct.pack("<II", column, style) + data)

    sheet = (row(0) + cell(7, 0, 0, struct.pack("<I", 0)) + cell(6, 1, 0, _w("값"))
             + row(1, 0x10) + cell(6, 0, 0, _w("secret"))
             + row(2) + cell(2, 0, 1, struct.pack("<I", 25 << 2 | 3)) + cell(5, 1, 2, struct.pack("<d", 45356.0))
             + row(3) + cell(3, 0, 0, b"\x07") + cell(4, 1, 0, b"\x01"))
    content = _zip({
        "xl/workbook.bin": _r12(156, struct.pack("<II", 0, 1) + _w("r1") + _w("이진")),
        "xl/_rels/workbook.bin.rels": rels, "xl/s.bin": sheet, "xl/ss.bin": _r12(19, b"\x00" + _w("이름")),
        "xl/st.bin": _r12(617) + _r12(47, bytes(4)) + _r12(47, struct.pack("<HH", 0, 10))
        + _r12(47, struct.pack("<HH", 0, 14)) + _r12(618)})
    result = parse_workbook(content)
    assert _pipe_rows(result["markdown"]) == [["이름", "값"], ["25.00%", "2024-03-05"],
                                              ["#DIV/0!", "TRUE"]]
    assert "secret" not in result["markdown"] and result["engine"] == "xlsb"


# ------------------------------------------------------------------------------------------------ xls

def _r8(kind: int, data: bytes = b"") -> bytes:
    return struct.pack("<HH", kind, len(data)) + data


def _compound(stream: bytes, name: str = "Workbook") -> bytes:
    stream = stream.ljust(max(4096, -(-len(stream) // 512) * 512), b"\0")
    count = len(stream) // 512

    def entry(label, kind, start, size, child=0xFFFFFFFF):
        raw = label.encode("utf-16-le")
        return (raw.ljust(64, b"\0") + struct.pack("<HBBIII", len(raw) + 2, kind, 1, 0xFFFFFFFF, 0xFFFFFFFF, child)
                + bytes(36) + struct.pack("<III", start, size, 0))
    fat = [0xFFFFFFFD, 0xFFFFFFFE, *range(3, count + 2), 0xFFFFFFFE]
    fat += [0xFFFFFFFF] * (128 - len(fat))
    header = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
              + bytes(6) + struct.pack("<9I", 0, 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0)
              + struct.pack("<109I", 0, *[0xFFFFFFFF] * 108))
    directory = (entry("Root Entry", 5, 0xFFFFFFFE, 0, 1) + entry(name, 2, 2, len(stream))).ljust(512, b"\0")
    return header + struct.pack("<128I", *fat) + directory + stream


def _xls(records: bytes, encrypted: bool = False) -> bytes:

    def bof(kind):
        return _r8(0x0809, struct.pack("<HHHHII", 0x600, kind, 0, 0, 0, 0))

    formats = _r8(0x041E, struct.pack("<HHB", 164, 4, 1) + "0.0%".encode("utf-16-le"))
    xfs = b"".join(_r8(0x00E0, struct.pack("<HH", 0, number) + bytes(16)) for number in (0, 164, 14))

    def text(value):
        return struct.pack("<HB", len(value), 1) + value.encode("utf-16-le")

    sst = _r8(0x00FC, struct.pack("<II", 2, 2) + text("이름") + text("값"))
    head = bof(5) + (_r8(0x002F, bytes(6)) if encrypted else b"") + formats + xfs

    def bound(offset):
        return _r8(0x0085, struct.pack("<IBBBB", offset, 0, 0, 1, 1) + "표".encode("utf-16-le"))

    offset = len(head) + len(bound(0)) + len(sst) + 4
    return _compound(head + bound(offset) + sst + _r8(0x000A) + bof(16) + records + _r8(0x000A))


def test_xls_values_formats_and_hidden_rows():

    def number(r, c, x, v):
        return _r8(0x0203, struct.pack("<HHHd", r, c, x, v))


    def string(r, c, i):
        return _r8(0x00FD, struct.pack("<HHHI", r, c, 0, i))

    records = (_r8(0x0208, struct.pack("<8H", 1, 0, 3, 255, 0, 0, 0x20, 15)) + string(0, 0, 0) + string(0, 1, 1)
               + number(1, 0, 0, 999) + number(2, 0, 1, 0.256) + number(2, 1, 2, 45356)
               + _r8(0x0205, struct.pack("<HHHBB", 3, 0, 0, 42, 1))
               + _r8(0x00BD, struct.pack("<HHHIHIH", 4, 0, 0, 5 << 2 | 2, 0, 6 << 2 | 2, 1)))
    result = parse_workbook(_xls(records))
    assert _pipe_rows(result["markdown"]) == [["이름", "값"], ["25.6%", "2024-03-05"], ["#N/A", ""], ["5", "6"]]
    assert any("xls/xlsb" in warning for warning in result["warnings"])
    assert "999" not in result["markdown"] and result["engine"] == "xls" and "## 표" in result["markdown"]
    assert _code(_xls(records, encrypted=True)) == "encrypted_document"


# ------------------------------------------------------------------------------------------------ hostile input

def test_encrypted_and_foreign_files():
    assert _code(_compound(b"x", "EncryptedPackage")) == "encrypted_document"
    assert _code(_compound(b"x", "BodyText")) == "unsupported_format"
    assert _code(_zip({"word/document.xml": "<a/>"})) == "unsupported_format"
    assert _code(b"hello") == "unsupported_format"
    assert _code(b"") == "empty"


def test_zip_bombs_entities_and_damage_are_refused():
    assert _code(_zip({"xl/workbook.xml": b"<a>" + b" " * 50_000_000 + b"</a>"})) == "parser_limit"
    bomb = '<!DOCTYPE a [<!ENTITY x "xxxx">]><workbook><sheets/></workbook>'
    assert _code(_zip({"xl/workbook.xml": bomb})) == "unsupported"
    assert _code(_zip({"xl/workbook.xml": bomb.encode("utf-16")})) == "unsupported"
    good = _book(lambda w, s: s.append(["a", "b"]))
    generator = random.Random(3)
    for content in (good, _xls(_r8(0x0203, struct.pack("<HHHd", 0, 0, 0, 1.0)))):
        for _ in range(300):
            broken = bytearray(content[:generator.randrange(len(content) // 2, len(content) + 1)])
            for _ in range(generator.randrange(1, 8)):
                broken[generator.randrange(len(broken))] = generator.randrange(256)
            try:
                parse_workbook(bytes(broken))
            except DocumentParseError:
                pass


def test_forged_legacy_sizes_are_refused():
    huge = _r8(0x0200, struct.pack("<IIHHH", 0, 0xFFFFFFF0, 0, 256, 0))
    assert _code(_xls(huge)) == "unsupported_format"


# ------------------------------------------------------------------------------------------------ CSV

@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-16-le", "cp949"])
@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_csv_encodings_and_delimiters(encoding, delimiter):
    text = delimiter.join(["id", "이름", "비고"]) + "\r\n" + delimiter.join(["001", "홍길동", '"줄\n바꿈"']) + "\r\n"
    result = parse_csv(text.encode(encoding))
    assert _pipe_rows(result["markdown"]) == [["id", "이름", "비고"], ["001", "홍길동", "줄<br>바꿈"]]


def test_csv_comments_titles_ragged_rows_and_tab():
    result = parse_csv("# 출처: 통계청\n연도별 현황\na,b,c\n2020,1.50,\n2021,2\n2022,3,4,5\n".encode())
    assert result["markdown"].startswith("# 출처: 통계청\n\n연도별 현황\n\n| a | b | c |  |")
    assert "| 2020 | 1.50 |  |  |" in result["markdown"]
    assert parse_csv(b"a\tb,c\n1\t2,3\n", tab=True)["engine"] == "tsv"


@pytest.mark.parametrize("content, code", [
    (b"<!DOCTYPE html><html><form>login</form></html>", "unsupported_format"),
    (b"\n <html>\n<body>a,b\nc,d</body></html>", "unsupported_format"),
    (b"Just a sentence.\nAnd another one without columns.\n", "not_a_table"),
    (b"Hello there my good friend, this is a letter to you.\nAs you know, we were all very happy to see you.\n",
     "not_a_table"),
    (b"a,b\n" + b'1,"' + b"x" * 200_000, "not_a_table"),
    (b"a,b\n\x00\x01\x02,3\n", "decode_error"),
    (b"   \n", "empty"),
], ids=["login", "html", "prose", "letter", "open-quote", "binary", "blank"])
def test_csv_refuses_what_is_no_table(content, code):
    assert _code(content, parse_csv) == code


def test_hostile_ranges_and_repeats_are_cheap():
    columns = '<col min="1" max="16384" hidden="1"/>' * 2000
    parts = {"xl/workbook.xml": '<workbook xmlns:r="r"><sheets><sheet name="s" r:id="a"/></sheets></workbook>',
             "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="a" Type="x/worksheet" Target="s.xml"/>'
             "</Relationships>", "xl/s.xml": f"<worksheet><cols>{columns}</cols><sheetData/></worksheet>"}
    assert _code(_zip(parts)) == "parser_limit"
    wide = "table:number-columns-repeated='16000'"
    row = ('<table:table-row table:number-rows-repeated="1000000">'
           f'{_cell("v", wide)}</table:table-row>')
    body = (f'<table:table table:name="h" table:style-name="no">{row * 2000}</table:table>'
            f'<table:table table:name="s"><table:table-row>{_cell("a")}{_cell("b")}</table:table-row></table:table>')
    styles = '<style:style style:name="no"><style:table-properties table:display="false"/></style:style>'
    assert _pipe_rows(parse_workbook(_ods(body, styles))["markdown"]) == [["a", "b"]]


def test_multiplied_strings_stay_bounded():
    def build(workbook, sheet):
        for number in range(130):
            sheet.append(["x" * 30_000, number])
            sheet.cell(number + 1, 1).number_format = "@" * 200
    result = parse_workbook(_book(build))
    assert not result["full_text"] and len(result["markdown"]) <= sheets.MAX_OUTPUT_CHARS


def test_a_sparse_comb_is_fast():
    def build(workbook, sheet):
        for number in range(1, 3000, 2):
            sheet.cell(1, number, "h")
            sheet.cell(number, 1, "v")
    assert parse_workbook(_book(build))["markdown"]


def test_an_empty_column_between_labels_and_numbers_does_not_part_them():
    def build(workbook, sheet):
        sheet["D1"], sheet["E1"] = "1월", "2월"
        for row, name in enumerate(("서울", "부산", "대구"), 2):
            for column, value in ((1, row), (2, name), (4, row * 10), (5, row * 11)):
                sheet.cell(row, column, value)
        sheet["B6"] = "합계"
    assert ["3", "부산", "30", "33"] in _pipe_rows(parse_workbook(_book(build))["markdown"])


def test_text_boxes_are_read_and_hidden_ones_are_not():
    stream = io.BytesIO()
    workbook = xlsxwriter.Workbook(stream, {"in_memory": True})
    sheet = workbook.add_worksheet("s")
    sheet.insert_textbox(0, 0, "제목 상자\n둘째 줄")
    sheet.insert_textbox(20, 0, "아래 상자 <b>")
    sheet.write_row(5, 0, ["이름", "값"])
    sheet.write_row(6, 0, ["가", 1])
    workbook.close()
    markdown = parse_workbook(stream.getvalue())["markdown"]
    assert markdown.startswith("## s\n\n제목 상자\n둘째 줄\n\n|") and markdown.endswith("\n\n아래 상자 &lt;b>")
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    drawing = parts["xl/drawings/drawing1.xml"].replace(b"<xdr:cNvPr ", b'<xdr:cNvPr hidden="1" ')
    assert "상자" not in parse_workbook(_zip(parts | {"xl/drawings/drawing1.xml": drawing}))["markdown"]
    box = "<draw:frame><draw:text-box><text:p>상자 글</text:p></draw:text-box></draw:frame>"
    names = 'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"'
    body = (f'<table:table {names} table:name="s"><table:shapes>{box}</table:shapes><table:table-row>{_cell("하나")}'
            f'{_cell("둘")}</table:table-row></table:table><table:table {names} table:name="h" table:style-name="no">'
            f'<table:shapes>{box.replace("글", "숨김")}</table:shapes></table:table>')
    styles = '<style:style style:name="no"><style:table-properties table:display="false"/></style:style>'
    markdown = parse_workbook(_ods(body, styles))["markdown"]
    assert "상자 글" in markdown and "숨김" not in markdown


def test_merged_cells_are_written_plainly_only_when_room_is_short():
    def build(workbook, sheet):
        for row in [["지역", None, "수"], *[["가" * 8, "나" * 8, number] for number in range(60_000)]]:
            sheet.append(row)
        sheet.merge_cells("A1:B1")
    page = parse_workbook(_book(build))
    assert "<table>" not in page["markdown"] and _pipe_rows(page["markdown"])[-1][-1] == "59999"
    assert "<table>" in parse_workbook(_book(lambda book, sheet: (sheet.append(["a", None]), sheet.append([1, 2]),
                                                                 sheet.merge_cells("A1:B1"))))["markdown"]


def test_many_sheets_open_and_far_too_many_are_refused(monkeypatch):
    def build(count):
        return lambda workbook, sheet: [workbook.create_sheet(f"s{number}").append([number, "x"]) for number in range(count)]
    assert "## s274" in parse_workbook(_book(build(275)))["markdown"]
    monkeypatch.setattr(sheets, "MAX_SHEETS", 20)
    assert _code(_book(build(21))) == "parser_limit"


def test_western_text_is_read_and_other_encodings_are_still_refused():
    western = "Dépense;Montant;Año\nÉcole;£168;2024\nCafé;£12;2025\n"
    assert _pipe_rows(parse_csv(western.encode("cp1252"))["markdown"])[1] == ["École", "£168", "2024"]
    japanese = "名前,住所\n" + "東京都,日本語の文章\n" * 5
    for encoding in ("shift_jis", "euc_jp", "gb18030"):
        try:
            japanese.encode(encoding).decode("cp949")
        except UnicodeDecodeError:
            assert _code(japanese.encode(encoding), parse_csv) == "decode_error"
    assert _code(b"a,b\n\x00\x01,2\n", parse_csv) == "decode_error"
    assert "x y" not in parse_csv(("a,b\n" + "1,2\n" * 500 + "x\x02y,3\n").encode())["markdown"]


def test_a_huge_sheet_leaves_room_for_the_sheets_after_it(monkeypatch):
    monkeypatch.setattr(sheets, "MAX_OUTPUT_CHARS", 200_000)

    def build(workbook, sheet):
        for number in range(3_000):
            sheet.append([number, "가" * 80])
        for name in ("b", "c"):
            workbook.create_sheet(name).append([f"{name}의 값", 7])
    page = parse_workbook(_book(build))
    assert page["warnings"] and "| b의 값 | 7 |" in page["markdown"] and "| c의 값 | 7 |" in page["markdown"]
    assert 190_000 < len(page["markdown"]) <= 200_000
