"""The OCR process itself: decoding, limits, and pages with known text. Needs the extra `ocr`; reading needs the models."""

from io import BytesIO
import re
import time

import pytest

pytest.importorskip("onnxruntime")
np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")
Image = pytest.importorskip("PIL.Image")

from PIL import ImageDraw  # noqa: E402

from local_crawler import ocr, ocr_worker  # noqa: E402
from local_crawler.document_base import DocumentParseError  # noqa: E402
from local_crawler.ocr_grid import Box, find_grids, fit_boxes, ink  # noqa: E402
from local_crawler.ocr_models import models_folder  # noqa: E402
from local_crawler.ocr_worker import Refused, pdf_pages, pictures  # noqa: E402
from ocr_pages import available_fonts, draw_page, font, wrong  # noqa: E402

needs_models = pytest.mark.skipif(not ocr.ocr_status(models_folder())["ready"] or not available_fonts(),
                                  reason="the OCR models or the Korean fonts are not on this computer")


def saved(image, kind, **options) -> bytes:
    out = BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


def dot(mode="L", size=(100, 60), color=0, paper=255):
    """A light picture with a dark square at the top left."""
    image = Image.new(mode, size, paper)
    image.paste(color, (0, 0, 20, 20))
    return image


def one(content):
    (picture, notes), = pictures(content)
    assert picture.dtype == np.uint8 and picture.ndim == 3 and picture.shape[2] == 3
    return picture, notes


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "TIFF", "GIF", "BMP", "JPEG2000", "WEBP", "AVIF"])
def test_every_format_is_decoded(kind):
    picture, notes = one(saved(dot("RGB", color=(0, 0, 0), paper=(255, 255, 255)), kind))
    assert picture[10, 10].max() < 60 and picture[50, 90].min() > 200 and notes == []


@pytest.mark.parametrize("image, kind", [
    (dot("CMYK", color=(0, 0, 0, 255), paper=(0, 0, 0, 0)), "JPEG"),
    (dot().convert("P"), "PNG"),
    (dot("1", color=0, paper=1), "TIFF"),
    (dot("LA", color=(0, 255), paper=(0, 0)), "PNG"),
    (dot("RGBA", color=(0, 0, 0, 255), paper=(0, 0, 0, 0)), "WEBP"),
    (Image.fromarray(np.where(np.arange(6000).reshape(60, 100) % 100 < 20, 100, 60000).astype(np.uint16)), "PNG"),
    (Image.fromarray(np.where(np.arange(6000).reshape(60, 100) % 100 < 20, 10, 4000).astype(np.uint16)), "TIFF"),
], ids=["cmyk", "palette", "one-bit", "alpha", "alpha-webp", "16-bit", "12-bit"])
def test_every_kind_of_pixel_becomes_dark_on_white(image, kind):
    picture, _ = one(saved(image, kind))
    assert picture[10, 10].max() < 60 and picture[50, 90].min() > 200


def test_fax_pages_have_square_pixels_and_keep_their_order():
    pages = [dot("1", (1728, 1100), 0, 1), dot("1", (1728, 1100), 1, 0)]
    content = saved(pages[0], "TIFF", save_all=True, append_images=pages[1:], compression="group4", dpi=(204, 98))
    found = [picture for picture, _ in pictures(content)]
    assert [picture.shape for picture in found] == [(2290, 1728, 3)] * 2
    assert found[0][10, 10, 0] == 0 and found[1][10, 10, 0] == 255


def test_the_direction_a_camera_noted_is_followed():
    exif = Image.Exif()
    exif[0x0112] = 6                # turn 90 degrees clockwise to look at it
    picture, _ = one(saved(dot("RGB", color=(0, 0, 0), paper=(255, 255, 255)), "JPEG", exif=exif))
    assert picture.shape == (100, 60, 3) and picture[10, 50].max() < 60


@pytest.mark.parametrize("kind", ["GIF", "WEBP", "PNG"])
def test_only_the_first_step_of_an_animation_is_read_and_the_rest_counted(kind):
    steps = [dot("RGB", color=(0, 0, 0), paper=(255, 255, 255)), dot("RGB", color=(255, 0, 0), paper=(0, 0, 255))]
    picture, notes = one(saved(steps[0], kind, save_all=True, append_images=[steps[1], steps[0]]))
    assert picture[10, 10].max() < 60 and "전체 3장" in notes[0]


def test_a_long_tiff_is_cut_off_and_says_so(monkeypatch):
    monkeypatch.setattr(ocr_worker, "MAX_FRAMES", 3)
    content = saved(dot(), "TIFF", save_all=True, append_images=[dot()] * 5)
    notes = [notes for _, notes in pictures(content)]
    assert len(notes) == 3 and "6장 가운데 앞의 3장만" in notes[2][0]


def test_a_large_picture_is_reduced_and_a_tiny_one_padded():
    assert max(one(saved(dot(size=(9000, 300)), "PNG"))[0].shape) == ocr_worker.MAX_EDGE
    assert one(saved(dot(size=(20, 5)), "PNG"))[0].shape == (32, 32, 3)


def refusal(content):
    with pytest.raises(Refused) as caught:
        list(pictures(content))
    return caught.value.args


def test_too_many_pixels_are_refused_before_decoding():
    # A PNG that claims 60000 x 60000 pixels and holds none.
    import struct
    import zlib
    header = struct.pack(">IIBBBBB", 60000, 60000, 8, 2, 0, 0, 0)
    chunk = b"IHDR" + header
    content = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + chunk + struct.pack(">I", zlib.crc32(chunk)) + b"\0\0\0\0IDAT"
    start = time.monotonic()
    code, message = refusal(content)
    assert code == "parser_limit" and "60000×60000" in message and time.monotonic() - start < 5


def noise(seed=1, size=(400, 300)):
    return Image.fromarray(np.random.default_rng(seed).integers(0, 255, (size[1], size[0], 3), np.uint8))


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "TIFF", "GIF", "BMP", "JPEG2000", "WEBP", "AVIF"])
def test_truncated_and_damaged_files_are_refused_and_never_crash(kind):
    content = saved(noise(), kind)
    assert refusal(content[:len(content) // 2])[0] == "unsupported_format"
    pick = np.random.default_rng(7)
    for _ in range(15):
        broken = bytearray(content)
        for at in pick.integers(0, len(content), 8):
            broken[at] = int(pick.integers(0, 256))
        try:
            list(pictures(bytes(broken)))
        except Refused:
            pass


@pytest.mark.parametrize("content", [b"", b"hello", b"%PDF-1.7", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 9 9\n",
                                     b"<svg xmlns='http://www.w3.org/2000/svg'/>"])
def test_other_files_are_not_taken_for_pictures(content):
    # Among them EPS, for which Pillow would start Ghostscript.
    assert refusal(content)[0] == "unsupported_format"


def test_pdf_pages_are_drawn_upright_and_wrong_numbers_skipped():
    content = saved(dot("RGB", (595, 842), (0, 0, 0), (255, 255, 255)), "PDF", resolution=72)
    (number, _, picture), = pdf_pages(content, [1, 2, 0])
    assert number == 1 and abs(picture.shape[0] - 842 * 200 / 72) < 3 and picture[10, 10].max() < 60
    with pytest.raises(Refused) as caught:
        list(pdf_pages(b"%PDF-1.7 nothing", [1]))
    assert caught.value.args[0] == "unsupported_format"


def test_a_protected_pdf_is_drawn_only_when_that_was_decided():
    from pypdf import PdfReader, PdfWriter
    for password in ("", "secret"):
        writer = PdfWriter(clone_from=PdfReader(BytesIO(saved(dot(), "PDF"))))
        writer.encrypt(password, "owner", algorithm="RC4-128")
        out = BytesIO()
        writer.write(out)
        with pytest.raises(Refused) as caught:
            list(pdf_pages(out.getvalue(), [1]))
        assert caught.value.args[0] == "encrypted_document"
        if password:
            with pytest.raises(Refused):
                list(pdf_pages(out.getvalue(), [1], unlocked=True))
        else:
            assert len(list(pdf_pages(out.getvalue(), [1], unlocked=True))) == 1


def table(levels, uprights, size=(800, 400)):
    """levels: (y, x0, x1), uprights: (x, y0, y1)."""
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for y, x0, x1 in levels:
        draw.line((x0, y, x1, y), fill="black", width=2)
    for x, y0, y1 in uprights:
        draw.line((x, y0, x, y1), fill="black", width=2)
    return image


def spans(image):
    return [[(p.row, p.column, p.rowspan, p.colspan) for p in grid.cells] for grid in find_grids(ink(np.array(image)), 30)]


def test_grids_with_merged_cells_open_sides_and_broken_rules():
    full = [(y, 50, 750) for y in (50, 150, 250)]
    assert spans(table(full, [(x, 50, 250) for x in (50, 400, 750)])) == [
        [(0, 0, 1, 1), (0, 1, 1, 1), (1, 0, 1, 1), (1, 1, 1, 1)]]
    merged = table(full, [(50, 50, 250), (400, 150, 250), (750, 50, 250)])
    assert spans(merged) == [[(0, 0, 1, 2), (1, 0, 1, 1), (1, 1, 1, 1)]]
    # Korean official tables have no rule at the left and the right end.
    assert spans(table(full, [(400, 50, 250)])) == [[(0, 0, 1, 1), (0, 1, 1, 1), (1, 0, 1, 1), (1, 1, 1, 1)]]
    # A rule that is half there says neither "two cells" nor "one cell".
    assert spans(table(full, [(50, 50, 250), (400, 100, 250), (750, 50, 250)])) == [[]]
    # A frame around text is no table.
    assert spans(table([(50, 50, 750), (250, 50, 750)], [(50, 50, 250), (750, 50, 250)])) == []


def test_a_text_box_over_a_rule_is_cut_and_ink_without_a_box_gets_one():
    image = table([(y, 50, 750) for y in (50, 150, 250)], [(x, 50, 250) for x in (50, 400, 750)])
    ImageDraw.Draw(image).line((560, 200, 590, 200), fill="black", width=3)
    printed = ink(np.array(image))
    boxes = fit_boxes([Box(400, 100, 500, 30), Box(200, 200, 60, 30)], find_grids(printed, 30), printed, 30)
    assert [(round(box.x), round(box.y), box.needs > 0) for box in boxes] == [(275, 100, False), (525, 100, False),
                                                                            (200, 200, False), (576, 200, True)]


def test_a_net_of_a_thousand_rules_stays_bounded():
    image = table([(y, 0, 3990) for y in range(5, 4000, 40)], [(x, 0, 3990) for x in range(5, 4000, 12)], (4000, 4000))
    start = time.monotonic()
    assert all(not grid.cells for grid in find_grids(ink(np.array(image)), 10))
    assert time.monotonic() - start < 30


def test_print_beside_a_line_that_the_detector_left_out_gets_a_box():
    printed = np.zeros((100, 600), np.uint8)
    printed[42:58, 20:200] = 1              # a found line
    for dot in range(210, 500, 10):
        printed[56:58, dot:dot + 2] = 1     # leaders are no characters
    printed[42:58, 520:530] = 1             # its page number
    boxes = fit_boxes([Box(110, 50, 190, 26)], [], printed, 26)
    assert [(round(box.x), box.needs > 0) for box in boxes] == [(110, False), (524, True)]


# --- reading -------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def worker():
    worker = ocr.OcrWorker(models_folder())
    yield worker
    worker.close()


def printed_text(markdown: str) -> str:
    """The text alone: without the marks of headings, lists, tables and escapes."""
    text = re.sub(r"\|( ---)? ?", "\n", re.sub(r"\\([^\w\s])", r"\1", markdown))
    return "\n".join(re.sub(r"^(#+ |- )", "", line) for line in text.splitlines())


def read(worker, image, kind="PNG", **options):
    return worker.read(saved(image, kind, **options), timeout=600)[0]


@needs_models
@pytest.mark.parametrize("kind, most", [("korean", 0.02), ("english", 0.02), ("columns", 0.02), ("hanja", 0.05)])
def test_clean_pages_are_read_in_order(worker, kind, most):
    page = draw_page(kind, 11, name=available_fonts()[0])
    reading = read(worker, page.image)
    errors, length = wrong(page.text, printed_text(reading.markdown))
    assert errors <= most * length, reading.markdown
    assert reading.markdown.startswith("#") and page.headings[0] in reading.markdown.splitlines()[0]
    assert reading.angle == 0 and reading.confidence > 0.9


@needs_models
def test_every_number_stays_in_its_cell(worker):
    page = draw_page("mixed", 11, name=available_fonts()[-1])
    reading = read(worker, page.image)
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in reading.markdown.splitlines()
            if line.startswith("|")][2:]
    assert rows == page.cells


@needs_models
def test_hanja_behind_a_number_is_not_lost_without_a_word(worker):
    page = Image.new("RGB", (900, 400), "white")
    letters = font("batang" if "batang" in available_fonts() else available_fonts()[0], 32)
    for row, text in enumerate(("1) 利用資料", "농지세를 내는 사람은 74.6%이다.", "2) 分析方法")):
        ImageDraw.Draw(page).text((60, 60 + 100 * row), text, font=letters, fill="black")
    markdown = read(worker, page).markdown
    assert "利用資料" in markdown and "分析方法" in markdown and "74.6%" in markdown and "。" not in markdown


@needs_models
def test_equal_digits_in_condensed_print_are_all_kept(worker):
    text = "총 인원 3,300,000명 가운데 100%가 2022년에 신청했다"
    letters = font(available_fonts()[0], 30)
    line = Image.new("RGB", (round(letters.getlength(text)) + 40, 60), "white")
    ImageDraw.Draw(line).text((20, 30), text, font=letters, fill="black", anchor="lm")
    page = Image.new("RGB", (900, 300), "white")
    page.paste(line.resize((round(line.width * 0.65), 60)), (40, 100))
    markdown = read(worker, page).markdown
    assert all(number in markdown for number in ("3,300,000", "100%", "2022"))


@needs_models
@pytest.mark.parametrize("turn", [90, 180, 270, 2, -1.5])
def test_turned_pages_are_uprighted(worker, turn):
    page = draw_page("korean", 12, name=available_fonts()[0], dpi=150)
    reading = read(worker, page.image.rotate(-turn, expand=True, fillcolor="white"))
    errors, length = wrong(page.text, printed_text(reading.markdown))
    assert errors <= 0.03 * length
    assert abs((reading.angle + turn + 180) % 360 - 180) < 0.4


@needs_models
def test_a_picture_without_text_is_empty_and_noise_invents_nothing(monkeypatch):
    for image in (Image.new("RGB", (600, 400), "white"), noise(size=(600, 400)), Image.radial_gradient("L").resize((600, 400))):
        with pytest.raises(DocumentParseError) as caught:
            ocr.parse_image(saved(image, "PNG"))
        assert caught.value.code == "empty"
    ocr.shared_worker().close()


@needs_models
def test_a_hostile_picture_does_not_stop_the_next_one(worker):
    with pytest.raises(DocumentParseError):
        worker.read(saved(noise(), "PNG")[:5000], timeout=300)
    page = draw_page("korean", 13, name=available_fonts()[0])
    assert page.headings[0] in read(worker, page.image, "JPEG", quality=80).markdown


@needs_models
def test_scanned_pdf_pages_are_read_by_number():
    pages = [draw_page("korean", seed, name=available_fonts()[0], dpi=150) for seed in (1, 2, 3)]
    content = saved(pages[0].image, "PDF", save_all=True, append_images=[p.image for p in pages[1:]], resolution=150)
    readings = ocr.read_pdf_pages(content, [3, 1], timeout=900)
    ocr.shared_worker().close()
    assert sorted(readings) == [1, 3]
    for number, reading in readings.items():
        errors, length = wrong(pages[number - 1].text, printed_text(reading.markdown))
        assert errors <= 0.03 * length
