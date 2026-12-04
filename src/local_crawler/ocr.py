"""Optional OCR for scanned PDF pages (off unless CRAWLER_OCR=on).

Only pages whose text layer is empty are rendered and recognized. OCR text is returned
exactly as the engine produced it: no spelling, number or formula correction. Install
with `pip install -e ".[ocr]"` plus a Tesseract executable and its language data.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterable, Iterator
from typing import Protocol

LANGS_PATTERN = re.compile(r"[A-Za-z0-9_]{1,40}(\+[A-Za-z0-9_]{1,40}){0,9}")


class OcrEngine(Protocol):
    name: str

    def iter_pages(self, content: bytes, numbers: Iterable[int], *, dpi: int,
                   langs: str) -> Iterator[tuple[int, str, float | None]]:
        """Yield (page number, recognized text, mean confidence 0-100 or None) per page."""


class OcrUnavailable(RuntimeError):
    """OCR was enabled but its packages or the Tesseract executable are missing."""


class TesseractEngine:
    """Render with pypdfium2 and recognize with Tesseract through pytesseract."""

    name = "tesseract"

    def __init__(self, executable: str = ""):
        status = tesseract_status(executable)
        if not status["available"]:
            raise OcrUnavailable(status["reason"])
        import pytesseract

        if status.get("executable"):
            pytesseract.pytesseract.tesseract_cmd = status["executable"]
        self._pytesseract = pytesseract

    def iter_pages(self, content, numbers, *, dpi, langs):
        import pypdfium2

        document = pypdfium2.PdfDocument(content)
        try:
            for number in numbers:
                page = document[number - 1]
                try:
                    image = page.render(scale=dpi / 72).to_pil()
                finally:
                    page.close()
                data = self._pytesseract.image_to_data(
                    image, lang=langs, output_type=self._pytesseract.Output.DICT)
                yield number, _join_words(data), _mean_confidence(data)
        finally:
            document.close()


def _join_words(data: dict) -> str:
    """Rebuild lines from Tesseract's word table without changing any word."""
    lines: dict[tuple, list[str]] = {}
    for index, word in enumerate(data.get("text", [])):
        if word and word.strip():
            key = (data["block_num"][index], data["par_num"][index], data["line_num"][index])
            lines.setdefault(key, []).append(word)
    paragraphs: dict[tuple, list[str]] = {}
    for (block, paragraph, _), words in lines.items():
        paragraphs.setdefault((block, paragraph), []).append(" ".join(words))
    return "\n\n".join("\n".join(rows) for rows in paragraphs.values()).strip()


def _mean_confidence(data: dict) -> float | None:
    values = []
    for word, confidence in zip(data.get("text", []), data.get("conf", [])):
        try:
            value = float(confidence)
        except (TypeError, ValueError):
            continue
        if word and word.strip() and value >= 0:
            values.append(value)
    return round(sum(values) / len(values), 1) if values else None


def tesseract_status(executable: str = "") -> dict:
    """What `doctor` reports: packages, executable, version and installed languages."""
    status: dict = {"available": False, "packages": {}}
    for module in ("pypdfium2", "pytesseract"):
        try:
            __import__(module)
            status["packages"][module] = True
        except ImportError:
            status["packages"][module] = False
    if not all(status["packages"].values()):
        status["reason"] = 'OCR packages are not installed; run: pip install -e ".[ocr]"'
        return status
    path = executable or shutil.which("tesseract") or ""
    if not path:
        status["reason"] = ("The Tesseract executable was not found on PATH; install it or set "
                            "CRAWLER_TESSERACT_PATH.")
        return status
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = path
    try:
        status["version"] = str(pytesseract.get_tesseract_version())
        status["languages"] = sorted(pytesseract.get_languages(config=""))
    except Exception as exc:  # the executable failed to run
        status["reason"] = f"Tesseract could not be run ({type(exc).__name__})."
        return status
    status.update(available=True, executable=path)
    return status
