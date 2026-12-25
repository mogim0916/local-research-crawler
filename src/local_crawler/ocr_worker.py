"""The OCR process (see `native_process`). Only here are pictures and scanned PDF pages decoded and read."""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

from .native_process import Refused, serve

MAX_PIXELS = 80_000_000             # A3 at 600 dpi; refused before anything is decoded
MAX_EDGE = 5000                     # larger pictures are reduced to this before they are read
MAX_FRAMES = 50
PDF_DPI = 200
MEMORY_LIMIT = 1536 * 1024 * 1024
_FORMATS = ("PNG", "JPEG", "TIFF", "GIF", "BMP", "JPEG2000", "WEBP", "AVIF")


def pictures(content: bytes) -> Iterator[tuple[object, list[str]]]:
    """Every frame as an RGB array, with what there is to say about it."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None           # checked here, with our own limit and before decoding
    try:
        image = Image.open(BytesIO(content), formats=_FORMATS)
    except Exception as exc:
        raise Refused("unsupported_format", "image_invalid: 읽을 수 있는 그림 파일이 아닙니다.") from exc
    with image:
        # Pages are frames only in TIFF; elsewhere they are the steps of an animation or a second view of a photo.
        frames, paged = getattr(image, "n_frames", 1), image.format == "TIFF"
        for number in range(min(frames, MAX_FRAMES) if paged else 1):
            notes = []
            if number == 0 and frames > 1 and not paged:
                notes.append(f"움직이는 그림의 첫 장면만 읽었습니다(전체 {frames}장).")
            if paged and number == MAX_FRAMES - 1 and frames > MAX_FRAMES:
                notes.append(f"그림 {frames}장 가운데 앞의 {MAX_FRAMES}장만 읽었습니다.")
            try:
                image.seek(number)
                width, height = image.size
                if width * height > MAX_PIXELS:
                    raise Refused("parser_limit", f"image_pixel_limit: 그림이 너무 큽니다({width}×{height}픽셀).")
                if image.format == "JPEG":
                    image.draft(None, (MAX_EDGE, MAX_EDGE))
                yield _rgb(image), notes
            except Refused:
                raise
            except MemoryError:
                raise
            except Exception as exc:
                raise Refused("unsupported_format",
                              "image_damaged: 그림 파일이 손상되었거나 끝까지 전송되지 않았습니다.") from exc


def _rgb(image):
    import numpy as np
    from PIL import Image, ImageOps
    image.load()
    dpi = image.info.get("dpi")
    image = ImageOps.exif_transpose(image)
    if image.mode.startswith("I") or image.mode == "F":
        values = np.asarray(image).astype(np.float32)
        # 16 bits of grey. Files of 10 or 12 bits, and numbers without a fixed range, use their own brightest value.
        top = 65535.0 if values.max() > 4095 else max(float(values.max()), 1.0)
        image = Image.fromarray((values.clip(0, top) * (255 / top)).astype(np.uint8))
    if image.has_transparency_data:
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    image = image.convert("RGB")
    width, height = image.size
    # A fax has half as many rows as columns per inch.
    if (isinstance(dpi, tuple) and len(dpi) == 2 and all(20 < float(d) < 3000 for d in dpi)
            and 1.2 < float(dpi[0]) / float(dpi[1]) < 5):
        height = round(height * float(dpi[0]) / float(dpi[1]))
    scale = min(1.0, MAX_EDGE / max(width, height))
    size = max(1, round(width * scale)), max(1, round(height * scale))
    if size != image.size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    if min(size) < 32:
        image = ImageOps.pad(image, (max(32, size[0]), max(32, size[1])), color="white")
    return np.asarray(image)


def pdf_pages(content: bytes, numbers: list[int], *, unlocked: bool = False) -> Iterator[tuple[int, tuple[float, float], object]]:
    """The chosen pages with their size in points, drawn as RGB arrays. No forms, scripts, links or attachments are touched.

    `unlocked`: see `_pdf_access`. A protected file is refused without it, also if it opens without a password.
    """
    from contextlib import closing
    import math
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    try:
        document = pdfium.PdfDocument(content)
    except pdfium.PdfiumError as exc:
        locked = exc.err_code in {raw.FPDF_ERR_PASSWORD, raw.FPDF_ERR_SECURITY}
        raise Refused("encrypted_document" if locked else "unsupported_format",
                      "pdf_encrypted: 암호가 걸린 PDF입니다." if locked else "pdf_invalid: PDF를 열 수 없습니다.") from exc
    with document:
        if raw.FPDF_GetSecurityHandlerRevision(document) != -1 and not unlocked:
            raise Refused("encrypted_document", "pdf_encrypted: 암호가 걸린 PDF입니다.")
        for number in numbers:
            if not 1 <= number <= len(document):
                continue
            try:
                with closing(document[number - 1]) as page:
                    size = page.get_size()
                    edge = max(size)
                    if not math.isfinite(edge) or edge < 1:
                        continue
                    with closing(page.render(scale=min(PDF_DPI / 72, MAX_EDGE / edge), may_draw_forms=False,
                                             rev_byteorder=True, limit_image_cache=True)) as bitmap:
                        # Without the padding at the end of every row, and as a copy: the bitmap is freed.
                        picture = bitmap.to_numpy()[:, :, :3].copy()
            except pdfium.PdfiumError:
                continue                    # a damaged page costs only itself
            yield number, size, picture


def main(arguments: list[str]) -> int:
    folder, threads = Path(arguments[0]), int(arguments[1])

    def prepare():
        from .ocr_models import DETECT, GENERAL, KOREAN
        from .ocr_page import Reader
        import PIL.Image
        import pypdfium2.raw  # noqa: F401  (loaded before the door is closed)
        PIL.Image.init()
        reader = Reader(folder / DETECT.name, folder / KOREAN.name, folder / GENERAL.name, threads=threads)

        def answer(request: dict, content: bytes, send) -> None:
            if request["kind"] == "pdf":
                for number, size, picture in pdf_pages(content, request["numbers"], unlocked=request["unlocked"]):
                    send({"number": number, "size": size, "reading": reader.page(picture)})
                return
            for number, (picture, notes) in enumerate(pictures(content), 1):
                reading = reader.page(picture)
                reading["warnings"] += notes
                send({"number": number, "reading": reading})
        return answer

    return serve(prepare, memory=MEMORY_LIMIT)
