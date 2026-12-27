"""PDF pages with a known answer, written here: what `read_pages` makes of them must be what a reader sees."""

from __future__ import annotations

import random
import re
import time
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from local_crawler.document_base import DocumentParseError
from local_crawler.pdf_layout import document_facts, read_pages

KOREAN_FONT = Path("C:/Windows/Fonts/malgun.ttf")
FONTS = {"F": "Helvetica", "B": "Helvetica-Bold", "M": "Courier", "X": "CMMI10"}
# Widths of Helvetica in thousandths, for the characters the tests measure.
WIDTHS = dict(zip(" !'(),-./0123456789:;", (278, 278, 191, 333, 333, 278, 333, 278, 278, *[556] * 10, 278, 278)))
WIDTHS.update(zip("abcdefghijklmnopqrstuvwxyz", (556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
                                                 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500)))
WIDTHS.update(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
                                                 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611)))


def width(text: str, size: float = 10) -> float:
    return sum(WIDTHS.get(char, 556) for char in text) * size / 1000


def name(value: str) -> NameObject:
    return NameObject("/" + value)


def numbers(*values) -> ArrayObject:
    return ArrayObject([FloatObject(value) for value in values])


class Page:
    """A page of 612 by 792 points; heights are measured from the top."""

    def __init__(self, rotate: int = 0):
        self.parts: list[bytes] = []
        self.rotate, self.links, self.fields = rotate, [], []
        self.marks: list[tuple[int, str]] = []

    def raw(self, data: bytes) -> Page:
        self.parts.append(data)
        return self

    def text(self, x: float, y: float, text: str, size: float = 10, font: str = "F", *, mode: int = 0, color=(0, 0, 0),
             matrix=(1, 0, 0, 1), tag: str = "") -> Page:
        data = text.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", rb"\(").replace(b")", rb"\)")
        a, b, c, d = matrix
        body = b"BT /%s %g Tf %d Tr %g %g %g rg %g %g %g %g %g %g Tm (%s) Tj ET" % (
            font.encode(), size, mode, *color, a, b, c, d, x, 792 - y, data)
        if tag:
            body = b"/%s <</MCID %d>> BDC " % (tag.encode(), len(self.marks)) + body + b" EMC"
            self.marks.append((len(self.marks), tag))
        return self.raw(body)

    def lines(self, x: float, y: float, lines, size: float = 10, font: str = "F", pitch: float = 0, **options) -> float:
        """Lines under each other; returns the height below them."""
        for line in lines:
            self.text(x, y, line, size, font, **options)
            y += pitch or 1.2 * size
        return y

    def rule(self, x0: float, y0: float, x1: float, y1: float) -> Page:
        return self.raw(b"0 0 0 RG 0.5 w %g %g m %g %g l S" % (x0, 792 - y0, x1, 792 - y1))

    def box(self, x0: float, y0: float, x1: float, y1: float, color=(0.9, 0.9, 0.9)) -> Page:
        return self.raw(b"%g %g %g rg %g %g %g %g re f" % (*color, x0, 792 - y1, x1 - x0, y1 - y0))

    def picture(self, x0: float, y0: float, x1: float, y1: float) -> Page:
        return self.raw(b"q %g 0 0 %g %g %g cm /Im Do Q" % (x1 - x0, y1 - y0, x0, 792 - y1))

    def grid(self, xs, ys, thin_areas: bool = False) -> Page:
        for x in xs:
            self.box(x, ys[0], x + 0.6, ys[-1], (0, 0, 0)) if thin_areas else self.rule(x, ys[0], x, ys[-1])
        for y in ys:
            self.box(xs[0], y, xs[-1], y + 0.6, (0, 0, 0)) if thin_areas else self.rule(xs[0], y, xs[-1], y)
        return self


def build(*pages: Page, forms: dict | None = None, properties: dict | None = None, finish=None) -> bytes:
    writer = PdfWriter()
    fonts = DictionaryObject()
    for key, base in FONTS.items():
        fonts[name(key)] = writer._add_object(DictionaryObject({
            name("Type"): name("Font"), name("Subtype"): name("Type1"), name("BaseFont"): name(base),
            name("Encoding"): name("WinAnsiEncoding")}))
    image = DecodedStreamObject()
    image.set_data(b"\x80")
    image.update({name("Type"): name("XObject"), name("Subtype"): name("Image"), name("Width"): NumberObject(1),
                  name("Height"): NumberObject(1), name("BitsPerComponent"): NumberObject(8),
                  name("ColorSpace"): name("DeviceGray")})
    objects = DictionaryObject({name("Im"): writer._add_object(image)})
    for key, (data, children) in (forms or {}).items():
        form = DecodedStreamObject()
        form.set_data(data)
        form.update({name("Type"): name("XObject"), name("Subtype"): name("Form"), name("BBox"): numbers(0, 0, 612, 792),
                     name("Resources"): DictionaryObject({name("Font"): fonts, name("XObject"): DictionaryObject(
                         {name(child): objects.raw_get(name(child)) for child in children})})})
        objects[name(key)] = writer._add_object(form)
    for page in pages:
        target = writer.add_blank_page(612, 792)
        stream = DecodedStreamObject()
        stream.set_data(b"\n".join(page.parts))
        target[name("Contents")] = writer._add_object(stream.flate_encode())
        target[name("Resources")] = DictionaryObject({name("Font"): fonts, name("XObject"): objects})
        if page.rotate:
            target[name("Rotate")] = NumberObject(page.rotate)
        notes = ArrayObject()
        for (x0, y0, x1, y1), address in page.links:
            notes.append(writer._add_object(DictionaryObject({
                name("Type"): name("Annot"), name("Subtype"): name("Link"), name("Rect"): numbers(x0, 792 - y1, x1, 792 - y0),
                name("A"): DictionaryObject({name("S"): name("URI"), name("URI"): TextStringObject(address)})})))
        for (x0, y0, x1, y1), value, flags in page.fields:
            notes.append(writer._add_object(DictionaryObject({
                name("Type"): name("Annot"), name("Subtype"): name("Widget"), name("FT"): name("Tx"), name("T"): TextStringObject("f"),
                name("V"): TextStringObject(value), name("Ff"): NumberObject(flags), name("Rect"): numbers(x0, 792 - y1, x1, 792 - y0)})))
        if notes:
            target[name("Annots")] = notes
    if properties:
        writer.add_metadata(properties)
    if finish:
        finish(writer)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def read(content: bytes, first: int = 1, last: int | None = None, seconds: float = 60):
    return read_pages(content, first, last or first, deadline=time.monotonic() + seconds)


def one(page: Page, **options):
    return read(build(page, **options))[0]


def kinds(layout) -> list[tuple[str, str]]:
    return [(block.kind, block.markdown) for block in layout.blocks]


def in_order(text: str, *parts: str) -> bool:
    places = [text.find(part) for part in parts]
    return -1 not in places and places == sorted(places)


PROSE = ("The harbour was quiet that morning and the", "boats lay close to the wall as if they were", "waiting for a wind that nobody expected to",
         "come before the evening bell had rung twice", "over the roofs of the old town by the river")
OTHER = ("Further inland the fields had been cut early", "and the hay stood in low heaps along the road", "where two men were loading the last of three",
         "carts while a third kept count on a slate and", "called the numbers out for all of them to hear")


# ---------------------------------------------------------------- characters, words, lines

def test_drawing_order_does_not_matter():
    letters = []
    for row, line in enumerate(PROSE):
        x = 72.0
        for char in line:
            if char != " ":
                letters.append((x, 100 + 12 * row, char))
            x += width(char)
    random.Random(3).shuffle(letters)
    page = Page()
    for x, y, char in letters:
        page.text(x, y, char)
    assert one(page).markdown == " ".join(PROSE)


def test_words_come_from_gaps_when_the_file_has_no_spaces():
    page, x = Page(), 72.0
    for word in PROSE[0].split():
        page.text(x, 100, word)
        x += width(word) + 2.2                      # set tight, as in a justified line
    assert one(page).markdown == PROSE[0]


@pytest.mark.parametrize("rotate, matrix, place", [
    (0, (0, 1, -1, 0), lambda i: (100 + 12 * i, 700)),            # text turned on an upright page
    (90, (0, 1, -1, 0), lambda i: (100 + 12 * i, 700)),           # a landscape page
    (180, (-1, 0, 0, -1), lambda i: (500, 700 - 12 * i)),
])
def test_turned_pages_and_turned_text(rotate, matrix, place):
    page = Page(rotate)
    for i, line in enumerate(PROSE):
        page.text(*place(i), line, matrix=matrix)
    layout = one(page)
    assert layout.markdown == " ".join(PROSE)
    assert (layout.width, layout.height) == ((792, 612) if rotate == 90 else (612, 792))
    box = layout.blocks[0].box
    assert 0 <= box[0] < box[2] <= layout.width and 0 <= box[1] < box[3] <= layout.height


def test_a_stamp_at_the_side_stays_out_of_the_lines():
    page = Page()
    page.lines(72, 100, PROSE)
    page.text(30, 400, "Received in the archive", matrix=(0, 1, -1, 0))
    layout = one(page)
    assert layout.markdown == " ".join(PROSE) + "\n\nReceived in the archive"
    assert layout.facts["turned_characters"] == len("Receivedinthearchive")


def test_letters_drawn_twice_and_accents_drawn_over_letters():
    page = Page().text(72, 100, "Total 1,234 units").text(72.3, 100, "Total 1,234 units")
    page.text(72, 130, "caf").text(72 + width("caf"), 130, "e").text(72 + width("caf") + 1.1, 130, "´")
    layout = one(page)
    assert "Total 1,234 units" in layout.markdown and layout.markdown.count("Total") == 1
    assert "café" in layout.markdown


def test_one_sign_for_two_equal_letters_gives_both():
    def finish(writer):
        cmap = DecodedStreamObject()
        cmap.set_data(b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap 1 begincodespacerange <00> <FF> "
                      b"endcodespacerange 2 beginbfchar <71> <00660066> <7A> <00660069> endbfchar "
                      b"1 beginbfrange <61> <70> <0061> endbfrange 1 beginbfrange <72> <79> <0072> endbfrange endcmap end end")
        writer.pages[0]["/Resources"]["/Font"]["/F"][name("ToUnicode")] = writer._add_object(cmap)
    assert one(Page().text(72, 100, "staq ozce"), finish=finish).markdown == "staff ofice"


def test_words_divided_at_the_line_end():
    page = Page()
    page.lines(72, 100, ("The well-known method depends on the regu-", "larity of the data and on a well-", "known limit from 2019-",
                         "2020 that soft\xad", "ware should keep in mind at all times here."))
    text = one(page).markdown
    assert "regularity" in text and "a well-known limit" in text and "2019-2020" in text and "software" in text


def test_text_a_reader_cannot_see_is_not_shown():
    page = Page()
    page.lines(72, 100, PROSE)
    page.text(72, 300, "SECRETINVISIBLE", mode=3).text(72, 320, "SECRETWHITE", color=(1, 1, 1)).text(900, 100, "SECRETOUTSIDE")
    page.box(72, 390, 300, 405, (0, 0, 0)).text(75, 401, "SECRETREDACTED")
    page.box(72, 420, 300, 440, (0, 0, 0.4)).text(75, 434, "Shown on a dark ground", color=(1, 1, 1))
    layout = one(page)
    assert "SECRET" not in layout.markdown and "Shown on a dark ground" in layout.markdown
    assert layout.facts["hidden_characters"] == len("SECRETINVISIBLE" + "SECRETWHITE" + "SECRETREDACTED")
    assert layout.facts["characters_outside"] == len("SECRETOUTSIDE")


def test_transparent_text_counts_only_over_a_picture_of_itself():
    def finish(writer):
        writer.pages[0]["/Resources"][name("ExtGState")] = DictionaryObject({
            name("Clear"): DictionaryObject({name("ca"): FloatObject(0)})})
    page = Page().picture(0, 200, 612, 792).picture(72, 88, 300, 104)
    page.raw(b"q /Clear gs").text(72, 100, "Shown as a picture").text(72, 400, "SECRET").raw(b"Q").text(72, 150, "Plain")
    layout = one(page, finish=finish)
    assert "Shown as a picture" in layout.markdown and "SECRET" not in layout.markdown
    assert layout.facts["pictured_characters"] == len("Shownasapicture") and layout.facts["hidden_characters"] == len("SECRET")


def test_transparent_text_over_letters_drawn_as_shapes_is_seen():
    def finish(writer):
        writer.pages[0]["/Resources"][name("ExtGState")] = DictionaryObject({
            name("Clear"): DictionaryObject({name("ca"): FloatObject(0)})})

    def shape(x, y, width, corners):
        # A jagged outline as tall as a line of text, in the coordinates of the page (from the bottom).
        steps = [(x + width * i / corners, 792 - y + (8 if i % 2 else 0)) for i in range(corners + 1)]
        path = f"{x} {792 - y} m " + " ".join(f"{a:.2f} {b:.2f} l" for a, b in steps[1:]) + " h f"
        return path.encode()

    page = Page()
    for x in range(72, 200, 30):
        page.raw(shape(x, 100, 28, 24))
    page.raw(shape(72, 300, 110, 6))
    page.raw(b"q /Clear gs").text(72, 100, "Terms (of use) apply.").text(72, 300, "SECRET").text(72, 400, "SECRET").raw(b"Q")
    layout = one(page, finish=finish)
    assert "Terms (of use) apply." in layout.markdown and "SECRET" not in layout.markdown
    assert layout.facts["pictured_characters"] == len("Terms(ofuse)apply.")


def test_text_states():
    scan = Page().picture(0, 0, 612, 792)
    layered = Page().picture(0, 0, 612, 792)
    layered.lines(72, 100, PROSE, mode=3)
    broken = Page()
    broken.lines(72, 100, ["\x81\x8d\x8f\x90\x9d".encode("latin-1").decode("cp1252", "ignore") or "??"])
    states = [layout.text_state for layout in read(build(Page(), scan, layered), 1, 3)]
    assert states == ["no_text", "scan", "text"]
    layer = read(build(Page(), scan, layered), 3)[0]
    assert layer.markdown == " ".join(PROSE) and layer.facts["ocr_layer_characters"] > 100


def test_a_font_without_a_unicode_map_is_called_broken():
    def finish(writer):
        cmap = DecodedStreamObject()
        ranges = b"".join(b"<%02X> <%04X>\n" % (code, 0xE000 + code) for code in range(32, 127))
        cmap.set_data(b"/CIDInit /ProcSet findresource begin begincmap 1 begincodespacerange <00> <FF> endcodespacerange "
                      b"95 beginbfchar\n" + ranges + b"endbfchar endcmap end")
        writer.pages[0]["/Resources"]["/Font"]["/F"][name("ToUnicode")] = writer._add_object(cmap)
    page = Page()
    page.lines(72, 100, PROSE)
    layout = read(build(page, finish=finish))[0]
    assert layout.text_state == "broken_text" and layout.facts["unreadable_characters"] > 100


# ---------------------------------------------------------------- reading order

def test_two_columns_under_a_title_across_both():
    page = Page().text(140, 80, "A Title That Runs Across Both Columns", 18, "B")
    page.lines(60, 120, PROSE)
    page.lines(320, 124, OTHER)                     # the lines of the columns do not stand level
    layout = one(page)
    assert layout.markdown == "# A Title That Runs Across Both Columns\n\n" + " ".join(PROSE) + "\n\n" + " ".join(OTHER)
    assert layout.facts["columns"] == 2


def test_three_columns_drawn_line_by_line():
    columns = [[f"{word} {i} of the first" for i in range(8)] for word in ("Alpha", "Bravo", "Gamma")]
    page = Page()
    for i in range(8):
        for x, column in zip((50, 230, 410), columns):
            page.text(x, 100 + 12 * i, column[i])
    text = one(page).markdown
    assert in_order(text, "Alpha 0", "Alpha 7", "Bravo 0", "Bravo 7", "Gamma 0", "Gamma 7")


def test_a_figure_across_the_columns_parts_the_page():
    page = Page()
    page.lines(60, 100, PROSE)
    page.lines(320, 100, OTHER)
    page.picture(60, 200, 540, 330).text(60, 350, "Figure 2: Boats and hay in the same week")
    page.lines(60, 390, [line.upper() for line in PROSE], 8)
    page.lines(320, 390, [line.upper() for line in OTHER], 8)
    layout = one(page)
    assert in_order(layout.markdown, PROSE[0], OTHER[0], "Figure 2:", PROSE[0].upper(), OTHER[0].upper())
    assert ("caption", "Figure 2: Boats and hay in the same week") in kinds(layout) and layout.facts["figures"] == 1


def test_the_names_of_a_table_on_the_blank_margin_of_a_chart_stay_beside_their_numbers():
    page = Page().picture(50, 72, 323, 245)                 # the picture is wider than what is drawn on it
    for x, y, label in ((219, 95, "Humans"), (180, 127, "YOLO"), (153, 163, "DPM"), (95, 182.3, "RCNN"), (160, 214.6, "D&T")):
        page.text(x, y, label, 6)
    for y, *row in ((170, "", "AP", "AP", "Best", "AP"), (182.3, "YOLO", "59.2", "53.3", "0.590", "45"),
                    (194.3, "R-CNN", "54.2", "10.4", "0.226", "26"), (206.2, "DPM", "43.2", "37.8", "0.458", "32"),
                    (218.2, "Parts [2]", "36.5", "17.8", "0.271", ""), (230.2, "D&T [4]", "-", "1.9", "0.051", "")):
        for x, cell in zip((293, 378, 408, 446, 515), row):
            if cell:
                page.text(x, y, cell)
    page.text(287, 250, "(b) Quantitative results on the three collections and").text(287, 262, "two more of paintings.")
    page.text(95, 256, "(a) Curves of precision and recall.")
    page.lines(72, 300, PROSE)
    text = one(page).markdown
    assert in_order(text, "Humans", "| YOLO | 59.2 | 53.3 | 0.590 | 45 |", "| R-CNN | 54.2 | 10.4 | 0.226 | 26 |",
                    "| DPM | 43.2 | 37.8 | 0.458 | 32 |", "| Parts [2] | 36.5 | 17.8 | 0.271 |", "| D&T [4] | - | 1.9 | 0.051 |",
                    "(b) Quantitative results"), text


def test_a_paragraph_goes_on_in_the_next_column_past_a_footnote():
    page = Page()
    y = page.lines(60, 100, PROSE)
    page.text(60, y, "and the watchman").text(60 + width("and the watchman") + 0.5, y - 4, "1", 6)
    page.text(60 + width("and the watchman") + 7, y, "looked at all of")
    page.text(60, 700, "1", 5).text(64, 703, "He kept the light for forty years.", 7)
    page.lines(320, 100, ["them with a patience that had grown over the", *OTHER])
    layout = one(page)
    assert "and the watchman[^1] looked at all of them with a patience" in layout.markdown
    assert "[^1]: He kept the light for forty years." in layout.markdown
    assert "footnote" in dict(kinds(layout))


def test_a_note_at_the_side_is_read_before_the_block_beside_it():
    page = Page()
    y = page.lines(200, 100, PROSE)
    y = page.lines(200, y + 14, OTHER)
    y = page.lines(200, y + 14, [line.upper() for line in PROSE], 8)
    page.lines(200, y + 14, [line.upper() for line in OTHER], 8)
    page.lines(72, 100 + 74, ("See the map", "at the end"), 8)
    text = one(page).markdown
    assert in_order(text, PROSE[-1], "See the map at the end", OTHER[0])


def test_order_of_a_tagged_page():
    page = Page()                                    # a box at the right that the author wants read first
    page.lines(60, 100, PROSE, tag="P")
    page.lines(320, 100, OTHER, tag="P")

    def finish(writer):
        target = writer.pages[0]
        tree = DictionaryObject({name("Type"): name("StructTreeRoot")})
        root = writer._add_object(tree)
        elements = [writer._add_object(DictionaryObject({
            name("Type"): name("StructElem"), name("S"): name("P"), name("P"): root, name("Pg"): target.indirect_reference,
            name("K"): ArrayObject([NumberObject(i) for i in ids])})) for ids in (range(5, 10), range(5))]
        tree[name("K")] = ArrayObject(elements)
        tree[name("ParentTree")] = writer._add_object(DictionaryObject({name("Nums"): ArrayObject([
            NumberObject(0), ArrayObject([elements[1]] * 5 + [elements[0]] * 5)])}))
        target[name("StructParents")] = NumberObject(0)
        writer._root_object[name("StructTreeRoot")] = root
        writer._root_object[name("MarkInfo")] = DictionaryObject({name("Marked"): BooleanObject(True)})
    content = build(page, finish=finish)
    text = read(content)[0].markdown
    assert document_facts(content)["tagged"]
    # Two blocks are too few to trust the tags against the page, so nothing may get lost or mixed either way.
    assert sorted(text.split("\n\n")) == sorted((" ".join(PROSE), " ".join(OTHER)))


# ---------------------------------------------------------------- headings, lists, notes, formulas

def test_heading_levels_are_the_same_on_every_page_of_the_document():
    pages = []
    for number in range(1, 4):
        page = Page()
        if number == 1:
            page.text(72, 80, "Harbour Report", 20, "B")
        page.text(72, 120, f"{number} Findings of part {number}", 14, "B")
        y = page.lines(72, 145, PROSE)
        page.text(72, y + 20, f"{number}.1 What was measured", 10, "B")
        page.lines(72, y + 40, OTHER)
        pages.append(page)
    content = build(*pages)
    first, second, _ = read(content, 1, 3)
    assert first.markdown.startswith("# Harbour Report\n\n## 1 Findings of part 1\n\n")
    assert "\n\n### 1.1 What was measured\n\n" in first.markdown
    assert second.markdown.startswith("## 2 Findings of part 2") and "### 2.1 What was measured" in second.markdown
    assert read(content, 2)[0].markdown == second.markdown


def test_lists_keep_their_marks_and_depth():
    page = Page()
    y = page.lines(72, 100, PROSE)
    for x, mark, text in ((80, "•", "Rope, forty metres of it, kept dry in the"), (90, "", "store below the deck"), (80, "•", "Lamps"),
                          (100, "–", "one for each side"), (80, "1.", "Leave before noon"), (80, "2.", "Return by the bell"),
                          (80, "(a)", "with the tide")):
        y += 12
        if mark:
            page.text(x, y, mark)
        page.text(x + (18 if mark == "(a)" else 12 if mark else 2), y, text)
    text = one(page).markdown
    assert "- Rope, forty metres of it, kept dry in the store below the deck\n- Lamps\n  - one for each side\n" in text
    assert "1. Leave before noon\n2. Return by the bell\n- (a) with the tide" in text


def test_raised_and_lowered_characters():
    page = Page().text(72, 100, "An area of 25 m").text(72 + width("An area of 25 m") + 0.2, 96, "2", 6)
    x = 72 + width("An area of 25 m") + 5
    page.text(x + 3, 100, "holds H").text(x + 3 + width("holds H") + 0.2, 102, "2", 6).text(x + 7 + width("holds H"), 100, "O at 10")
    page.text(x + 7.2 + width("holds HO at 10"), 96, "-3", 6)
    assert one(page).markdown == "An area of 25 m<sup>2</sup> holds H<sub>2</sub>O at 10<sup>-3</sup>"


def test_a_displayed_formula_is_a_block_of_its_own():
    page = Page()
    y = page.lines(72, 100, PROSE)
    page.text(200, y + 14, "E", font="X").text(212, y + 14, "=").text(224, y + 14, "mc", font="X").text(240, y + 10, "2", 6)
    page.lines(72, y + 40, OTHER)
    layout = one(page)
    assert [kind for kind, _ in kinds(layout)] == ["paragraph", "formula", "paragraph"]
    assert dict(kinds(layout))["formula"] == "E = mc<sup>2</sup>" and layout.facts["formulas"] == 1


def test_source_code_keeps_its_lines():
    page = Page()
    y = page.lines(72, 100, PROSE)
    y = page.lines(72, y + 20, ("def add(a, b):", "    return a + b"), 9, "M")
    page.lines(72, y + 20, OTHER)
    assert "```\ndef add(a, b):\n    return a + b\n```" in one(page).markdown


def test_page_text_cannot_become_markdown_structure():
    page = Page()
    page.lines(72, 100, ("# not a heading, only a sign that the writer", "put at the start of an ordinary line of text"))
    page.lines(72, 150, ("a <script>alert(1)</script> and *stars* in the", "middle of an ordinary line of text as well"))
    text = one(page).markdown
    assert text.startswith("\\# not") and "&lt;script>" in text and r"\*stars\*" in text


# ---------------------------------------------------------------- links, forms

def test_only_safe_links_are_kept_on_the_text_they_cover():
    page = Page().text(72, 100, "Read the full report or run this now please")
    x = 72 + width("Read the ")
    page.links = [((x, 90, x + width("full report"), 103), "https://example.org/a(b)?q=1"),
                  ((x + width("full report or "), 90, x + width("full report or run this"), 103), "javascript:alert(1)")]
    layout = one(page)
    assert layout.markdown == "Read the [full report](https://example.org/a%28b%29?q=1) or run this now please"
    assert layout.facts["links"] == 1 and layout.facts["links_left_out"] == 1


def test_values_of_form_fields_are_read_but_never_a_password():
    page = Page().text(72, 100, "Name:").text(72, 130, "Code:")
    page.fields = [((110, 90, 300, 104), "Kim Minsu", 0), ((110, 120, 300, 134), "hunter2", 1 << 13)]
    layout = one(page)
    assert "Name: Kim Minsu" in layout.markdown and "hunter2" not in str(layout)
    assert layout.facts["form_fields"] == 2


# ---------------------------------------------------------------- tables

def cells(page: Page, xs, y: float, texts, size: float = 9) -> None:
    for x, text in zip(xs, texts):
        if text:
            page.text(x + 4, y, text, size)


@pytest.mark.parametrize("thin_areas", [False, True])
def test_ruled_table_with_merged_cells_and_a_cell_of_two_lines(thin_areas):
    page = Page()
    page.lines(72, 80, PROSE)
    xs = [72, 180, 280, 380]
    for x in (72, 180, 480):
        page.grid([x], [160, 250], thin_areas) if thin_areas else page.rule(x, 160, x, 250)
    for x in (280, 380):
        page.box(x, 180, x + 0.6, 250, (0, 0, 0)) if thin_areas else page.rule(x, 180, x, 250)
    for y in (160, 200, 230, 250):
        page.box(72, y, 480, y + 0.6, (0, 0, 0)) if thin_areas else page.rule(72, y, 480, y)
    page.box(180, 180, 480, 180.6, (0, 0, 0)) if thin_areas else page.rule(180, 180, 480, 180)
    cells(page, xs, 185, ["Port"])
    cells(page, xs, 174, ["", "Boats in the year"])
    cells(page, xs, 194, ["", "2021", "2022", "2023"])
    cells(page, xs, 212, ["Old harbour at", "1,204", "-12.5%", "$3,300"])
    cells(page, xs, 223, ["the river"])
    cells(page, xs, 244, ["New", "7", "", "0.05"])
    layout = one(page)
    table = dict(kinds(layout))["table"]
    assert table == ('<table>\n<tr><td rowspan="2">Port</td><td colspan="3">Boats in the year</td></tr>\n'
                     "<tr><td>2021</td><td>2022</td><td>2023</td></tr>\n"
                     "<tr><td>Old harbour at the river</td><td>1,204</td><td>-12.5%</td><td>$3,300</td></tr>\n"
                     "<tr><td>New</td><td>7</td><td></td><td>0.05</td></tr>\n</table>")


def test_columns_without_a_rule_show_in_the_rows_that_share_them():
    page = Page().grid([72, 150, 220, 420], [100, 120, 140, 160])
    page.text(80, 114, "When").text(155, 114, "Friday").text(230, 114, "at noon in the large hall")
    page.text(80, 134, "Head").text(155, 134, "Office").text(230, 134, "Director").text(300, 134, "Kim").text(322, 134, "(02-111)")
    page.text(80, 154, "Clerk").text(155, 154, "Office").text(230, 154, "Officer").text(300, 154, "Lee").text(322, 154, "(02-222)")
    text = one(page).markdown
    assert "<td>Director</td><td>Kim</td><td>(02-111)</td>" in text and "<td>Officer</td><td>Lee</td><td>(02-222)</td>" in text
    assert '<td colspan="3">at noon in the large hall</td>' in text


def test_single_letters_far_apart_are_no_columns():
    page = Page().grid([72, 150, 320], [100, 120, 140, 160])
    for y, a, b in ((114, "D", "E"), (134, "F", "G"), (154, "H", "I")):
        page.text(80, y, "row").text(200, y, a).text(260, y, b)
    assert one(page).markdown.count("|") == 5 * 3


def test_values_that_stand_between_the_two_lines_of_their_name():
    page = Page()
    for y in (100, 120, 150, 180, 210):
        page.rule(72, y, 500, y)
    page.text(80, 114, "Course").text(300, 114, "2020").text(380, 114, "2021").text(450, 114, "2022")
    for y, first, second, values in ((132, "Reading", "for beginners", "123"), (162, "Writing", "and letters", "456"),
                                     (192, "Sums", "without paper", "789")):
        page.text(80, y, first).text(80, y + 13, second)
        for x, value in zip((300, 380, 450), values):
            page.text(x, y + 6.5, value + "7")
    text = one(page).markdown
    for row in ("| Reading<br>for beginners | 17 | 27 | 37 |", "| Sums<br>without paper | 77 | 87 | 97 |"):
        assert row in text.replace("Reading for", "Reading<br>for").replace("Sums without", "Sums<br>without")


def test_rows_without_rules_beside_a_name_for_all_of_them():
    page = Page().grid([72, 200, 320, 440], [100, 130, 200])
    page.text(80, 118, "Region").text(210, 118, "2025-").text(210, 128, "26").text(330, 118, "2024-").text(330, 128, "25")
    page.text(80, 175, "All towns")
    for y, name, value in ((145, "11", "1.5"), (165, "12", "-"), (185, "13", "3.5")):
        page.text(210, y, name).text(330, y, value)
    text = one(page).markdown
    assert "2025-<br>26" in text.replace("<br/>", "<br>") and "2024-<br>25" in text.replace("<br/>", "<br>")
    for name, value in (("11", "1.5"), ("12", "-"), ("13", "3.5")):
        assert f"<td>{name}</td><td>{value}</td>" in text
    assert '<td rowspan="3">All towns</td>' in text


def test_rows_over_the_whole_width_do_not_cut_a_table_in_pieces():
    page = Page()
    for number, y in enumerate((100, 180, 260, 340), 1):
        for v in (y, y + 20):
            page.rule(72, v, 520, v)
        for u in (120, 300):
            page.rule(u, y, u, y + 20)
        page.text(80, y + 14, f"{number}").text(130, y + 14, f"Company {number}").text(310, y + 14, "Paint and glue")
        page.text(80, y + 40, f"What the company {number} makes is told here in one line of text over all columns")
    page.rule(72, 400, 520, 400)
    text = one(page).markdown
    assert text.count("<table>") == 1 and text.count('<td colspan="3">What the company') == 4
    assert "<td>4</td><td>Company 4</td><td>Paint and glue</td>" in text


def test_long_texts_side_by_side_under_their_titles_are_a_table():
    page = Page().grid([72, 300, 520], [100, 130, 500])
    page.text(150, 120, "Before").text(380, 120, "After").text(80, 150, "(new)")
    for number in range(16):
        page.text(310, 150 + 20 * number, f"line {number} of the new law")
    text = one(page).markdown
    assert "| Before | After |" in text and "| (new) | line 0 of the new law" in text


def test_text_beside_a_ladder_of_small_boxes_is_no_single_cell():
    page = Page().grid([440, 470, 520], [100 + 20 * number for number in range(17)]).grid([72, 440], [100, 420])
    for number in range(16):
        page.text(80, 114 + 20 * number, f"{number} The amount from line {number} of the other form")
        page.text(446, 114 + 20 * number, f"{number}a")
    text = one(page).markdown
    assert "form<br" not in text and "| 3 The amount from line 3 of the other form | 3a |" in text


def test_frames_under_each_other_are_no_table():
    page = Page()
    for y in (100, 250, 400):
        page.grid([72, 520], [y, y + 60])
        page.text(80, y + 20, "Name of the owner").text(320, y + 20, "Number of the house 12")
        page.text(80, y + 40, "Street").text(320, y + 40, "17")
        page.text(72, y + 85, f"The text between the frames {y} goes on over the whole width of the page as text does")
    assert "| The text between" not in one(page).markdown and "The text between the frames 250" in one(page).markdown


def test_rows_without_rules_between_them_are_still_rows():
    page = Page()
    xs = [72, 180, 280, 380]
    page.grid(xs, [100, 120, 180])
    cells(page, xs, 114, ["Year", "Boats", "Loads"])
    for i, row in enumerate((["2021", "11", "1,100"], ["2022", "12", "1,200"], ["2023", "13", "1,300"], ["2024", "14", "1,400"])):
        cells(page, xs, 134 + 12 * i, row)
    assert one(page).markdown == ("| Year | Boats | Loads |\n| --- | --- | --- |\n| 2021 | 11 | 1,100 |\n| 2022 | 12 | 1,200 |\n"
                                  "| 2023 | 13 | 1,300 |\n| 2024 | 14 | 1,400 |")


def test_table_between_horizontal_rules_only():
    page = Page()
    page.lines(72, 80, PROSE)
    for y in (160, 178, 222):
        page.rule(72, y, 420, y)
    xs = [72, 200, 300, 360]
    for y, row in ((173, ["Port", "Boats", "Loads", "Share"]), (192, ["Old harbour", "1,204", "88", "61.2%"]), (204, ["New harbour", "77", "9", "3.9%"]),
                   (216, ["River bank", "690", "41", "34.9%"])):
        cells(page, xs, y, row)
    page.lines(72, 250, OTHER)
    text = one(page).markdown
    assert ("| Port | Boats | Loads | Share |\n| --- | --- | --- | --- |\n| Old harbour | 1,204 | 88 | 61.2% |\n"
            "| New harbour | 77 | 9 | 3.9% |\n| River bank | 690 | 41 | 34.9% |") in text
    assert in_order(text, PROSE[0], "| Port", OTHER[0])


def test_table_without_any_rules():
    page = Page()
    page.lines(72, 80, PROSE)
    xs = [72, 200, 300]
    for i, row in enumerate((["Port", "Boats", "Loads"], ["Old harbour", "1,204", "88"], ["New harbour", "77", "9"], ["River bank", "690", "41"])):
        cells(page, xs, 170 + 13 * i, row)
    page.lines(72, 250, OTHER)
    layout = one(page)
    assert "| Old harbour | 1,204 | 88 |\n| New harbour | 77 | 9 |" in layout.markdown
    assert layout.facts["tables_by_alignment"] == 1


def test_a_grid_that_words_run_across_stays_text():
    page = Page()
    page.grid([72, 180, 280, 380], [100, 120, 140, 160])
    for i, line in enumerate(PROSE[:3]):
        page.text(76, 114 + 20 * i, line.replace(" ", "\xa0"), 12)
        page.text(300, 114 + 20 * i, "".join(line.split())[:12], 12)
    layout = one(page)
    assert "|" not in layout.markdown and layout.facts["uncertain_tables"] == 1
    assert in_order(layout.markdown, "The", "boats", "waiting")


def test_a_table_goes_on_over_the_page_end_with_its_head():
    def part(start: int, count: int, top: float) -> Page:
        page = Page()
        ys = [top + 16 * i for i in range(count + 2)]
        page.grid([72, 200, 320, 440], ys)
        cells(page, [72, 200, 320], ys[0] + 12, ["Station", "Name", "Code"])
        for i in range(count):
            cells(page, [72, 200, 320], ys[i + 1] + 12, [f"S{start + i}", f"Quay {start + i}", f"Q-{start + i}"])
        return page
    first, second = read(build(part(1, 38, 90), part(39, 5, 90)), 1, 2)
    assert first.markdown.startswith("| Station | Name | Code |\n| --- |")
    assert second.markdown.startswith("| Station | Name | Code |\n| --- |") and "| S39 | Quay 39 | Q-39 |" in second.markdown
    assert second.facts["continues_table"] == second.facts["repeated_table_head"] == 1


def table_rows(page: Page) -> list[list[str]]:
    """The cells of the only table; an empty text for one that a span covers is left out."""
    html = dict(kinds(one(page)))["table"]
    if "<tr>" in html:
        return [[re.sub(r"<br/>", " ", cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", row)] for row in html.split("<tr>")[1:]]
    return [[cell.strip() for cell in row.strip("|").split("|")] for row in html.split("\n") if "---" not in row]


def yearbook(columns=(72, 172, 272, 372, 472), end: float = 260) -> Page:
    """A table as in yearbooks: rules round the head and between the columns, none between the rows."""
    page = Page()
    for x in columns:
        page.rule(x, 100, x, end)
    for y in (100, 130, end):
        page.rule(columns[0], y, columns[-1], y)
    return page


def test_rows_of_numbers_without_rules_between_them():
    page = yearbook()
    cells(page, (72, 172, 272, 372), 118, ("Year", "Farms", "Persons", "Share"))
    for i in range(6):
        cells(page, (72, 172, 272, 372), 150 + 18 * i, (f"{2015 + i}", f"{1100 + i}", f"{2900 + i}", f"{6 + i}.5"))
    assert table_rows(page)[1:] == [[f"{2015 + i}", f"{1100 + i}", f"{2900 + i}", f"{6 + i}.5"] for i in range(6)]


def test_a_name_beside_two_rows_of_numbers_belongs_to_both():
    page = yearbook()
    cells(page, (72, 172, 272, 372), 118, ("Year", "Seed", "Feed", "Labour"))
    for i in range(4):
        y = 150 + 28 * i
        cells(page, (72,), y + 5, (f"{2015 + i}",))
        cells(page, (172, 272, 372), y, (f"{500 + i}", f"{1900 + i}", f"{300 + i}"))
        cells(page, (172, 272, 372), y + 10, (f"({600 + i})", f"({1800 + i})", f"({400 + i})"))
    rows = table_rows(page)[1:]
    assert rows[:4] == [["2015", "500", "1900", "300"], ["(600)", "(1800)", "(400)"], ["2016", "501", "1901", "301"],
                        ["(601)", "(1801)", "(401)"]]


@pytest.mark.parametrize("start", (215, 66))                         # the second begins left of the first rule
def test_a_title_between_rows_of_numbers_stays_whole_and_the_numbers_find_their_columns(start):
    page = Page()
    for x in (72, 472):
        page.rule(x, 100, x, 300)
    for x in (172, 272, 372):
        page.rule(x, 100, x, 130)                                   # the columns are drawn in the head only
    for y in (100, 130, 300):
        page.rule(72, y, 472, y)
    cells(page, (72, 172, 272, 372), 118, ("Year", "Farms", "Persons", "Share"))
    for i in range(3):
        cells(page, (72, 172, 272, 372), 150 + 16 * i, (f"{2015 + i}", f"{1100 + i}", f"{2900 + i}", f"{6 + i}.5"))
        cells(page, (72, 172, 272, 372), 230 + 16 * i, (f"{2015 + i}", f"{3100 + i}", f"{4900 + i}", f"{7 + i}.5"))
    page.text(start, 208, "By size of the cultivated land", 9)
    rows = table_rows(page)
    assert ["2016", "1101", "2901", "7.5"] in rows and ["2017", "3102", "4902", "9.5"] in rows
    assert any("By size of the cultivated land" in row for row in rows)


def test_names_and_numbers_far_apart_are_read_across():
    page = Page()
    page.lines(72, 80, [" ".join(PROSE[:2]), " ".join(OTHER[:2])])
    names = ("Production of cement", "Imports for consumption", "Exports of clinker", "Stocks at the yearend", "Employment at the mill")
    for i, title in enumerate(names):
        page.text(72, 150 + 12 * i, title)
        for k, x in enumerate((330, 390, 450, 510)):
            if k == 2:
                page.text(x - 4, 146 + 12 * i, "e", 6)              # the raised mark of an estimate
            page.text(x, 150 + 12 * i, f"{12 + i * i},{100 + k}")
    page.lines(72, 240, [" ".join(PROSE[2:4]), " ".join(OTHER[2:4])])
    rows = table_rows(page)
    assert rows[-5][0] == "Production of cement" and rows[-1][0] == "Employment at the mill"
    assert rows[-1][1] == "28,100" and rows[-1][4] == "28,103"


def test_a_form_of_two_columns_in_a_frame_is_read_column_by_column():
    page = Page().grid([60, 300, 540], [100, 420])
    for i in range(8):
        page.text(70, 120 + 36 * i, f"{i + 1} Income of the left side")
        page.text(70, 132 + 36 * i, "read the notes to this box")
        page.text(310, 126 + 36 * i, f"{i + 11} Losses of the right side")
        page.text(310, 138 + 36 * i, "read the sheet to this box")
    text = one(page).markdown
    assert "|" not in text and in_order(text, "1 Income", "8 Income", "11 Losses", "18 Losses")


def test_the_second_of_two_raised_marks():
    page = Page().text(72, 100, "Ash and residues").text(147, 96, "1,", 6).text(153, 96, "2", 6).text(200, 100, "stood in heaps")
    page.lines(72, 130, PROSE)
    assert len(one(page).markdown.split("\n\n")[0].split("\n")) == 1 and "\n2" not in one(page).markdown


def test_the_source_and_notes_of_a_table_are_no_footers():
    pages = []
    for i in range(4):
        page = Page().text(72, 100, f"Chapter part {i} begins with these words")
        page.text(72, 700, "Source: Office of Statistics", 7).text(72, 710, "1) Since 2013 the costs are in one sum", 7)
        pages.append(page.text(72, 750, "Yearbook of the farms", 7))
    for layout in read(build(*pages), 1, 4):
        assert "Source: Office" in layout.markdown and "Since 2013" in layout.markdown
        assert "Yearbook of the farms" not in layout.markdown


def test_a_title_on_a_drawn_banner_is_a_heading():
    page = Page().picture(0, 0, 612, 60).text(40, 40, "Course Administration", 24)
    page.lines(72, 130, PROSE)
    assert "# Course Administration" in one(page).markdown


def test_dots_that_lead_to_a_value_are_no_columns():
    page = Page()
    for y in (100, 118, 136, 154):
        page.rule(72, y, 400, y)
    for i, (label, title) in enumerate((("1a", "Wages paid"), ("1b", "Wages not reported"), ("1c", "Tips"))):
        cells(page, [72, 100, 340], 112 + 18 * i, [label, title, f"{i + 1},200"])
        for k in range(12):
            page.text(210 + 10 * k, 112 + 18 * i, ".", 9)
    assert "| 1a | Wages paid | 1,200 |\n| 1b | Wages not reported | 2,200 |\n| 1c | Tips | 3,200 |" in one(page).markdown


def test_no_word_stands_in_two_tables():
    page = Page()
    for y in (100, 118, 136, 154, 172):
        page.rule(72, y, 480, y)
        page.rule(180, y + 1, 480, y + 1)                  # a second set of rules inside the first
    for i in range(4):
        cells(page, [72, 200, 300, 400], 112 + 18 * i, [f"Quay {i}", f"{i}11", f"{i}22", f"{i}33"])
    text = one(page).markdown
    assert [text.count(f"{i}{tail}") for i in range(4) for tail in ("11", "22", "33")] == [1] * 12


# ---------------------------------------------------------------- what repeats

def test_headers_footers_and_page_numbers_are_taken_out_but_not_chapter_titles():
    pages = []
    for number in range(1, 7):
        page = Page()
        page.text(72, 40, f"Harbour Office {'Yearbook' if number % 2 else 'Statistics'}", 8)
        if number == 3:
            page.text(72, 90, "Harbour Office Statistics", 18, "B")
        page.lines(72, 120, [f"{line} {number}" for line in PROSE])
        page.text(300, 760, f"- {number + 10} -", 8)
        pages.append(page)
    layouts = read(build(*pages), 1, 6)
    for number, layout in enumerate(layouts, 1):
        assert f"- {number + 10} -" not in layout.markdown and "Yearbook" not in layout.markdown
        assert {"header", "footer"} <= {block.kind for block in layout.blocks}
    assert layouts[2].markdown.startswith("# Harbour Office Statistics\n\n")
    assert read(build(*pages), 4)[0].markdown == layouts[3].markdown          # its neighbours are looked at as well


def test_titles_and_notes_that_count_like_pages_are_kept():
    pages = []
    for number, title in enumerate(("Annex1 Harbour dues", "Annex2 Ferry times", "Annex3 Names of boats"), 1):
        page = Page().text(72, 60, title, 11).text(300, 780, str(number), 9)
        page.lines(72, 120, PROSE)
        page.text(72, 758, str(number), 5).text(76, 762, f"Note about {title.split()[1].lower()} in the old town", 8)
        pages.append(page)
    for number, layout in enumerate(read(build(*pages), 1, 3), 1):
        assert f"Annex{number}" in layout.markdown and "Note about" in layout.markdown
        assert not layout.markdown.rstrip().endswith(str(number))


def test_pages_that_begin_alike_keep_their_first_lines():
    pages = []
    for number in range(1, 6):
        page = Page().text(72, 40, "Harbour Office", 8)
        page.lines(72, 80, [*PROSE, f"and the ferry number {number} was late", *OTHER])
        pages.append(page)
    for layout in read(build(*pages), 1, 5):
        assert layout.markdown.startswith(PROSE[0]) and "Harbour Office" not in layout.markdown
    alone = read(build(*(Page().text(72, 60, "Left blank on purpose").text(300, 760, str(n)) for n in range(1, 6))), 1, 5)
    assert [layout.markdown for layout in alone] == ["Left blank on purpose"] * 5


def test_a_paragraph_that_goes_on_over_the_page_end_is_marked():
    first, second = Page(), Page()
    first.lines(72, 100, PROSE)
    second.lines(72, 100, ("and so nobody was surprised when it did not.", *OTHER))
    assert "continues_paragraph" in read(build(first, second), 1, 2)[1].facts


# ---------------------------------------------------------------- Korean, Chinese, vertical writing

def korean_pdf(items) -> bytes:
    """Items of (x, y from the top, text, size) in Malgun Gothic, embedded by PDFium itself."""
    if not KOREAN_FONT.exists():
        pytest.skip("no Korean font on this computer")
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    data = KOREAN_FONT.read_bytes()
    document = pdfium.PdfDocument.new()
    page = document.new_page(612, 792)
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    font = raw.FPDFText_LoadFont(document, buffer, len(data), raw.FPDF_FONT_TRUETYPE, True)
    for x, y, text, size in items:
        item = raw.FPDFPageObj_CreateTextObj(document, font, size)
        encoded = ctypes.create_string_buffer((text + "\0").encode("utf-16-le"))
        raw.FPDFText_SetText(item, ctypes.cast(encoded, raw.FPDF_WIDESTRING))
        raw.FPDFPageObj_Transform(item, 1, 0, 0, 1, x, 792 - y)
        raw.FPDFPage_InsertObject(page, item)
    raw.FPDFPage_GenerateContent(page)
    output = BytesIO()
    document.save(output)
    raw.FPDFFont_Close(font)
    return output.getvalue()


def test_korean_spaces_and_line_joints():
    lines = ("항구에는 아침부터 배가 여러 척 들어와 있었고 사람들은", "바람이 불기를 기다리며 부두에 앉아 이야기를 나누었다.",
             "그날 들어온 배는 모두 1,204척으로 지난해보다 12.5% 많", "았다. 항구 사무소는 배가 많았다고 적었다.")
    text = read(korean_pdf([(72, 100 + 16 * i, line, 10) for i, line in enumerate(lines)]))[0].markdown
    assert "사람들은 바람이 불기를" in text and "1,204척으로 지난해보다 12.5% 많" in text
    assert "항구에는 아침부터 배가 여러 척" in text


def test_korean_words_without_space_characters():
    x, items = 72.0, []
    for word in ("보도자료는", "배포", "시점부터", "쓸", "수", "있다"):
        items.append((x, 100, word, 10))
        x += 10 * len(word) + 3
    assert read(korean_pdf(items))[0].markdown == "보도자료는 배포 시점부터 쓸 수 있다"


def test_chinese_gets_no_spaces_between_loose_characters():
    items = [(72 + 11.5 * i, 100, char, 10) for i, char in enumerate("港口今天早上有很多船")]
    items += [(72 + 11.5 * i, 118, char, 10) for i, char in enumerate("人們在等待風的到來")]
    assert read(korean_pdf(items))[0].markdown == "港口今天早上有很多船人們在等待風的到來"


def test_korean_outline_marks():
    items = [(72, 100, "□ 항구 이용 현황", 10), (84, 118, "○ 배는 모두 1,204척임", 10), (96, 136, "- 지난해보다 많음", 10), (84, 154, "○ 짐은 88톤임", 10)]
    assert read(korean_pdf(items))[0].markdown == ("- □ 항구 이용 현황\n  - ○ 배는 모두 1,204척임\n    - 지난해보다 많음\n  - ○ 짐은 88톤임")


# ---------------------------------------------------------------- limits and hostile files

def test_what_is_not_a_readable_pdf_is_refused():
    for content in (b"", b"not a pdf", b"%PDF-1.7\n" + b"garbage " * 200):
        with pytest.raises(DocumentParseError):
            read(content)
        with pytest.raises(DocumentParseError):
            document_facts(content)
    with pytest.raises(DocumentParseError, match="invalid_range"):
        read(build(Page()), 2)
    with pytest.raises(DocumentParseError, match="invalid_range"):
        read_pages(build(Page()), 0, 1, deadline=time.monotonic() + 5)


def test_encrypted_files_are_refused_with_and_without_a_user_password():
    for password in ("secret", ""):
        content = build(Page().text(72, 100, "text"), finish=lambda writer, word=password: writer.encrypt(word, "owner", algorithm="RC4-128"))
        with pytest.raises(DocumentParseError) as caught:
            read(content)
        assert caught.value.code == "encrypted_document"


def layered(shown: str, *, off=("Draft",), base: str = "", on=(), rows=(), member=None, finish=None, form_layer: str = "Draft") -> bytes:
    """A page with `shown`, and with "plan" on the layer Draft: marked, in a form drawn there, in a form of that layer,
    and in a typed field. The layer Final has the text "final"."""
    page = Page().text(72, 100, shown).raw(b"/OC /Draft BDC").text(72, 120, "plan marked").raw(b"/Fm Do EMC")
    page.raw(b"/OC /Final BDC").text(72, 180, "final").raw(b"EMC /Own Do")
    page.fields.append(((72, 300, 200, 312), "plan typed", 0))

    def layers(writer):
        groups = {key: writer._add_object(DictionaryObject({name("Type"): name("OCG"), name("Name"): TextStringObject("Layer")}))
                  for key in ("Draft", "Final")}
        config = DictionaryObject({name("OFF"): ArrayObject(groups[key] for key in off),
                                   name("ON"): ArrayObject(groups[key] for key in on)})
        if base:
            config[name("BaseState")] = name(base)
        writer.root_object[name("OCProperties")] = DictionaryObject({
            name("OCGs"): ArrayObject(groups.values()), name("D"): config})
        target = writer.pages[0]
        named = {key: writer._add_object(member(groups)) if member and key == "Draft" else group for key, group in groups.items()}
        target["/Resources"][name("Properties")] = DictionaryObject({name(key): value for key, value in named.items()})
        target["/Resources"]["/XObject"]["/Own"][name("OC")] = named[form_layer]
        target["/Annots"][0].get_object()[name("OC")] = named["Draft"]
        if finish:
            finish(writer)

    return build(page, forms={"Fm": (b"BT /F 10 Tf 72 652 Td (plan drawn) Tj ET", []),
                              "Own": (b"BT /F 10 Tf 72 632 Td (plan owned) Tj ET", [])}, finish=layers)


def member(policy: str, *keys: str):
    return lambda groups: DictionaryObject({name("Type"): name("OCMD"), name("P"): name(policy),
                                            name("OCGs"): ArrayObject(groups[key] for key in keys)})


@pytest.mark.parametrize(("options", "plan", "final"), [
    ({"off": []}, True, True),
    ({}, False, True),
    ({"off": [], "base": "OFF", "on": ["Final"]}, False, True),
    ({"off": [], "base": "OFF", "on": ["Draft"]}, True, False),
    ({"member": member("AnyOn", "Draft", "Final")}, True, True),
    ({"member": member("AllOn", "Draft", "Final")}, False, True),
    ({"off": ["Final"], "member": member("AllOff", "Final")}, True, False),
    ({"off": ["Final"], "member": lambda groups: DictionaryObject({name("Type"): name("OCMD"), name("VE"): ArrayObject(
        [name("And"), groups["Draft"], ArrayObject([name("Not"), groups["Draft"]])])})}, False, False),
])
def test_text_on_layers_that_are_off_is_no_text_of_the_page(options, plan, final):
    (layout,) = read(layered("Always here", **options))
    assert "Always here" in layout.markdown and ("final" in layout.markdown) == final
    for place in ("marked", "drawn", "owned", "typed"):
        assert (f"plan {place}" in layout.markdown) == plan, place
    hidden = 3 * len("planmarked") * (not plan) - (not plan) * 2 + len("final") * (not final)
    assert layout.facts.get("hidden_characters", 0) == hidden


def test_layers_of_a_protected_file_and_of_one_with_a_packed_table():
    lock = lambda writer: writer.encrypt("", "owner", algorithm="AES-128")          # noqa: E731
    (layout,) = read_pages(layered("Always here", finish=lock), 1, 1, deadline=time.monotonic() + 20, unlocked=True)
    assert "plan" not in layout.markdown and layout.facts["hidden_characters"] == 28
    plain = layered("Always here")
    head, table = plain[:plain.rindex(b"xref\n", 0, plain.rindex(b"startxref"))], PdfReader(BytesIO(plain))
    count, root = int(table.trailer["/Size"]), table.trailer.raw_get("/Root").idnum
    rows = b"".join(b"\1" + table.xref[0].get(i, 0).to_bytes(4, "big") for i in range(count)) + b"\1" + len(head).to_bytes(4, "big")
    packed = head + (b"%d 0 obj <</Type/XRef /Size %d /W [1 4 0] /Root %d 0 R /Length %d>> stream\n" % (
        count, count + 1, root, len(rows)) + rows + b"\nendstream endobj\nstartxref\n%d\n%%%%EOF\n" % len(head))
    (layout,) = read(b"\n\n" + packed)
    assert "Always here" in layout.markdown and "plan" not in layout.markdown


def test_a_cut_or_damaged_file_never_raises_anything_else():
    whole = build(*(Page().text(72, 100, f"Page {i}") for i in range(3)))
    source = random.Random(5)
    for _ in range(60):
        data = bytearray(whole[:source.randrange(20, len(whole))] if source.random() < 0.4 else whole)
        for _ in range(source.randrange(1, 30)):
            data[source.randrange(len(data))] = source.randrange(256)
        try:
            read(bytes(data), seconds=10)
            document_facts(bytes(data))
        except DocumentParseError:
            pass


def test_forms_that_draw_forms_cannot_hold_the_reader():
    forms = {"X0": (b"BT /F 9 Tf 10 10 Td (hello) Tj ET", [])}
    for i in range(1, 12):
        forms[f"X{i}"] = (b"/X%d Do " % (i - 1) * 10, [f"X{i - 1}"])
    content = build(Page().raw(b"/X11 Do"), Page().text(72, 100, "The next page is fine"), forms=forms)
    started = time.monotonic()
    first, second = read(content, 1, 2, seconds=20)
    assert time.monotonic() - started < 20
    assert first.facts["skipped"] == "too_complex" and first.blocks == ()
    assert second.markdown == "The next page is fine"


def test_forms_that_draw_themselves_are_not_unfolded():
    def finish(writer):
        objects = writer.pages[0]["/Resources"]["/XObject"]
        objects["/A"]["/Resources"]["/XObject"][name("A")] = objects.raw_get("/A")
    content = build(Page().raw(b"/A Do"), Page().text(72, 100, "Still here"), forms={"A": (b"/A Do /A Do", [])}, finish=finish)
    first, second = read(content, 1, 2, seconds=20)
    assert first.facts["skipped"] == "too_complex" and second.markdown == "Still here"


def test_a_page_with_a_million_characters_ends_in_time_and_says_what_is_missing():
    source = random.Random(1)
    page = Page().raw(b"BT /F 5 Tf " + b"".join(
        b"1 0 0 1 %d %d Tm (abcdefghij) Tj " % (source.randrange(600), source.randrange(790)) for _ in range(100_000)) + b"ET")
    started = time.monotonic()
    layout = read(build(page), seconds=15)[0]
    assert time.monotonic() - started < 25
    assert layout.facts.get("characters_left_out", 0) > 0 or layout.facts.get("skipped")


def test_a_deadline_in_the_past_gives_empty_pages_with_a_reason():
    pages = read_pages(build(Page().text(72, 100, "text"), Page()), 1, 2, deadline=time.monotonic() - 1)
    assert [page.facts["skipped"] for page in pages] == ["deadline", "deadline"] and not pages[0].markdown


# ---------------------------------------------------------------- the document

def test_document_facts():
    def finish(writer):
        parent = writer.add_outline_item("Part one", 0)
        writer.add_outline_item("Chapter two", 1, parent=parent)
        writer._root_object[name("Lang")] = TextStringObject("ko-KR")
    facts = document_facts(build(Page(), Page(), finish=finish, properties={
        "/Title": "Harbour report", "/Author": "항구 사무소", "/CreationDate": "D:20240229103000+09'00'"}))
    assert facts["pages"] == 2 and facts["title"] == "Harbour report" and facts["author"] == "항구 사무소"
    assert facts["created_at"] == "2024-02-29T10:30:00+09:00" and facts["modified_at"] is None
    assert facts["language"] == "ko-KR" and not facts["tagged"] and not facts["encrypted"]
    assert facts["outline"] == [{"level": 1, "title": "Part one", "page": 1}, {"level": 2, "title": "Chapter two", "page": 2}]


def test_blocks_stand_where_they_are_on_the_page():
    layout = one(Page().text(72, 100, "Alone on the page"))
    (block,) = layout.blocks
    assert block.page == layout.number == 1
    assert block.box == pytest.approx((72, 92, 72 + width("Alone on the page"), 102), abs=1.5)
    assert re.fullmatch(r"[a-z]+", block.kind)


def test_a_frame_drawn_as_an_area_hides_no_text():
    ring = b"0 0 0 rg 60 500 400 200 re 61 501 398 198 re f*"
    page = Page().raw(ring)
    page.lines(72, 120, PROSE)
    layout = one(page)
    assert layout.markdown == " ".join(PROSE) and "hidden_characters" not in layout.facts


def test_the_labels_of_a_figure_with_blank_replacement_text_are_read():
    page = Page()
    page.lines(72, 80, PROSE)
    page.raw(b"/Figure <</ActualText ( )>> BDC").text(100, 300, "Boats a year").text(100, 320, "1900").raw(b"EMC")
    text = one(page).markdown
    assert "Boats a year" in text and "1900" in text


def test_long_tables_of_figures_do_not_make_headings_of_the_text():
    page = Page()
    page.lines(72, 60, PROSE + OTHER + PROSE, 11)
    for i in range(45):
        for k in range(12):
            page.text(72 + 38 * k, 260 + 10 * i, f"{i}{k},{100 + i * k}", 7)
    assert not [block for block in one(page).blocks if block.kind == "heading"]
