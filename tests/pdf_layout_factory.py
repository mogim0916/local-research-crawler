"""Deterministic synthetic PDFs with positioned Unicode text and ruling lines.

Text uses a non-embedded Type0/Identity-H font whose ToUnicode CMap maps one
CID per distinct character, so pypdf recovers Korean and Latin text exactly.
Drawing operations cover the forms HWP/Word exports use for table borders:
stroked lines, stroked rectangles and thin filled rectangles.
"""
from __future__ import annotations

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject, NameObject,
                           NumberObject, TextStringObject)


def _cmap(chars: list[str]) -> bytes:
    lines = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
             "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
             "/CMapName /Synthetic-UCS def", "/CMapType 2 def",
             "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
    for start in range(0, len(chars), 100):
        chunk = chars[start:start + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for offset, char in enumerate(chunk, start + 1):
            lines.append(f"<{offset:04X}> <{char.encode('utf-16-be').hex().upper()}>")
        lines.append("endbfchar")
    lines += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(lines).encode("ascii")


def make_layout_pdf(pages: list[list[tuple]], *, encrypt_owner: str | None = None,
                    user_password: str = "", title: str | None = None) -> bytes:
    """pages: lists of ("text", x, y, string[, size]), ("line", x1, y1, x2, y2),
    ("rect", x, y, w, h) stroked or ("fill", x, y, w, h) filled operations."""
    chars = sorted({char for ops in pages for op in ops if op[0] == "text" for char in op[3]})
    codes = {char: index for index, char in enumerate(chars, 1)}
    writer = PdfWriter()
    tounicode = DecodedStreamObject()
    tounicode.set_data(_cmap(chars))
    descendant = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/BaseFont"): NameObject("/SyntheticGothic"),
        NameObject("/CIDSystemInfo"): DictionaryObject({
            NameObject("/Registry"): TextStringObject("Adobe"), NameObject("/Ordering"): TextStringObject("Identity"),
            NameObject("/Supplement"): NumberObject(0)}),
        NameObject("/DW"): NumberObject(1000)})
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/SyntheticGothic"), NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([writer._add_object(descendant)]),
        NameObject("/ToUnicode"): writer._add_object(tounicode)})
    resources = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    for ops in pages:
        page = writer.add_blank_page(width=595, height=842)
        parts = []
        for op in ops:
            kind = op[0]
            if kind == "text":
                _, x, y, text, *rest = op
                size = rest[0] if rest else 10
                hexed = "".join(f"{codes[char]:04X}" for char in text)
                parts.append(f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm <{hexed}> Tj ET")
            elif kind == "line":
                _, x1, y1, x2, y2 = op
                parts.append(f"0.5 w {x1} {y1} m {x2} {y2} l S")
            elif kind == "rect":
                _, x, y, w, h = op
                parts.append(f"0.5 w {x} {y} {w} {h} re S")
            elif kind == "fill":
                _, x, y, w, h = op
                parts.append(f"{x} {y} {w} {h} re f")
            else:
                raise ValueError(kind)
        stream = DecodedStreamObject()
        stream.set_data("\n".join(parts).encode("ascii"))
        page[NameObject("/Resources")] = resources
        page[NameObject("/Contents")] = writer._add_object(stream)
    if title:
        writer.add_metadata({"/Title": title})
    if encrypt_owner is not None:
        writer.encrypt(user_password=user_password, owner_password=encrypt_owner, algorithm="AES-128",
                       permissions_flag=0b1111_0000_0100)
    with BytesIO() as output:
        writer.write(output)
        return output.getvalue()


def ruled_table(x: float, top: float, widths: list[float], rows: list[list[str]], *,
                row_height: float = 20, size: float = 9, merges: dict | None = None,
                filled_borders: bool = False) -> list[tuple]:
    """A fully ruled grid. merges maps (row, col) -> (rowspan, colspan) for the
    anchor cell; covered internal borders are omitted and covered cells are empty."""
    merges = merges or {}
    covered = {}
    for (row, col), (rowspan, colspan) in merges.items():
        for r in range(row, row + rowspan):
            for c in range(col, col + colspan):
                if (r, c) != (row, col):
                    covered[(r, c)] = (row, col)
    xs = [x]
    for width in widths:
        xs.append(xs[-1] + width)
    ys = [top - row_height * index for index in range(len(rows) + 1)]
    ops = []

    def segment(x1, y1, x2, y2):
        if filled_borders:
            if y1 == y2:
                ops.append(("fill", x1, y1 - 0.25, x2 - x1, 0.5))
            else:
                ops.append(("fill", x1 - 0.25, y2, 0.5, y1 - y2))
        else:
            ops.append(("line", x1, y1, x2, y2))

    def anchor(r, c):
        return covered.get((r, c), (r, c))

    for r in range(len(rows) + 1):
        for c in range(len(widths)):
            if 0 < r < len(rows) and anchor(r - 1, c) == anchor(r, c):
                continue
            segment(xs[c], ys[r], xs[c + 1], ys[r])
    for c in range(len(widths) + 1):
        for r in range(len(rows)):
            if 0 < c < len(widths) and anchor(r, c - 1) == anchor(r, c):
                continue
            segment(xs[c], ys[r], xs[c], ys[r + 1])
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            if not value or (r, c) in covered:
                continue
            rowspan, colspan = merges.get((r, c), (1, 1))
            bottom = ys[r + rowspan]
            middle = (ys[r] + bottom) / 2 - size / 3
            ops.append(("text", xs[c] + 3, round(middle, 2), value, size))
    return ops
