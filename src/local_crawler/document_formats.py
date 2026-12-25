"""Every document format the crawler opens: how it is recognised and who reads it. A new format is one new row."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec


@dataclass(frozen=True, slots=True)
class DocumentFormat:
    name: str
    suffixes: tuple[str, ...]      # of its files, without the dot, the usual one first
    parser: str                    # "module:function", imported when the first such document arrives
    mimes: tuple[str, ...]         # the first one is its content type in answers
    engines: tuple[str, ...]       # the names of its readers in saved pages, former ones too
    select: str = ""               # the range its parser understands: "pages" or "chapters"
    needs: tuple[str, ...] = ()    # optional packages; without them the format counts as unsupported
    extra: str = ""                # what installs them: "local-crawler[extra]"

    def available(self) -> bool:
        return all(find_spec(name) is not None for name in self.needs)

    def load(self):
        module, function = self.parser.split(":")
        return getattr(import_module("." + module, __package__), function)


_OOXML, _ODF = "application/vnd.openxmlformats-officedocument.", "application/vnd.oasis.opendocument."
_SHEETS = {"needs": ("python_calamine",), "extra": "sheets"}
_ALL = (
    DocumentFormat("pdf", ("pdf",), "documents:_parse_pdf", ("application/pdf",), ("pdf_layout", "pypdf"), select="pages"),
    DocumentFormat("docx", ("docx", "docm"), "docx_reader:parse_docx",
                   (_OOXML + "wordprocessingml.document", "application/vnd.ms-word.document.macroenabled.12"),
                   ("docx", "python-docx")),
    DocumentFormat("doc", ("doc", "dot"), "doc97:parse_doc", ("application/msword",), ("doc97",)),
    DocumentFormat("hwp", ("hwp",), "hwp5:parse_hwp5", ("application/x-hwp", "application/vnd.hancom.hwp",
                                                       "application/haansofthwp", "application/hwp"), ("hwp5",)),
    DocumentFormat("hwpx", ("hwpx",), "hwpx:parse_hwpx", ("application/hwp+zip", "application/vnd.hancom.hwpx"), ("hwpx",)),
    DocumentFormat("odt", ("odt",), "odf_text:parse_odt", (_ODF + "text",), ("odt",)),
    DocumentFormat("rtf", ("rtf",), "rtf:parse_rtf", ("application/rtf", "text/rtf"), ("rtf",)),
    DocumentFormat("epub", ("epub",), "epub:parse_epub", ("application/epub+zip",), ("epub",), select="chapters"),
    DocumentFormat("pptx", ("pptx", "pptm", "ppsx"), "slides:parse_pptx",
                   (_OOXML + "presentationml.presentation", _OOXML + "presentationml.slideshow",
                    "application/vnd.ms-powerpoint.presentation.macroenabled.12"), ("pptx",)),
    DocumentFormat("ppt", ("ppt", "pps", "pot"), "ppt97:parse_ppt", ("application/vnd.ms-powerpoint",), ("ppt97",)),
    DocumentFormat("odp", ("odp",), "slides:parse_odp", (_ODF + "presentation",), ("odp",)),
    DocumentFormat("xlsx", ("xlsx", "xlsm"), "sheets:parse_workbook",
                   (_OOXML + "spreadsheetml.sheet", "application/vnd.ms-excel.sheet.macroenabled.12"), ("xlsx",), **_SHEETS),
    DocumentFormat("xls", ("xls",), "sheets:parse_workbook", ("application/vnd.ms-excel",), ("xls",), **_SHEETS),
    DocumentFormat("xlsb", ("xlsb",), "sheets:parse_workbook",
                   ("application/vnd.ms-excel.sheet.binary.macroenabled.12",), ("xlsb",), **_SHEETS),
    DocumentFormat("ods", ("ods",), "sheets:parse_workbook", (_ODF + "spreadsheet",), ("ods",), **_SHEETS),
    DocumentFormat("csv", ("csv",), "sheets:parse_csv", ("text/csv", "application/csv"), ("csv",)),
    DocumentFormat("tsv", ("tsv",), "sheets:parse_tsv", ("text/tab-separated-values",), ("tsv",)),
    DocumentFormat("image", ("png", "jpg", "jpeg", "tif", "tiff", "gif", "bmp", "webp", "jp2", "jpx", "jpf", "j2k", "j2c",
                             "avif"), "ocr:parse_image",
                   ("image/png", "image/jpeg", "image/tiff", "image/gif", "image/bmp", "image/webp", "image/jp2",
                    "image/avif"), ("ocr",), needs=("onnxruntime", "cv2", "numpy", "PIL"), extra="ocr"),
)
FORMATS = {item.name: item for item in _ALL if item.available()}
BY_SUFFIX = {suffix: item for item in FORMATS.values() for suffix in item.suffixes}
BY_ENGINE = {engine: item for item in _ALL for engine in item.engines}
# Also the ones that this installation cannot open, so that a reader learns what the file is.
KNOWN = {suffix: item for item in _ALL for suffix in item.suffixes}
MIME_NAMES = {mime: item.suffixes[0] for item in _ALL if item.name != "image" for mime in item.mimes}
# With the dot, as they stand at the end of a file name.
SUFFIXES = tuple("." + suffix for suffix in BY_SUFFIX)
# A web address that ends like a picture is often a page about it, such as "/wiki/File:Map.png".
LINK_SUFFIXES = tuple("." + suffix for suffix, item in BY_SUFFIX.items() if item.name != "image")
FORMAT_TEXT = ", ".join(name.upper() for name in FORMATS if name != "image") + (", 이미지(OCR)" if "image" in FORMATS else "")


def why_unsupported(suffix: str) -> str:
    item = KNOWN.get(suffix.lower().lstrip("."))
    if item is not None and item.name not in FORMATS:
        return f'{suffix} files need optional packages: pip install "local-crawler[{item.extra}]".'
    return f"{suffix or 'This file'} is not a supported document. Supported: {FORMAT_TEXT}."


def is_pdf_extraction(page: dict) -> bool:
    """Identify the parsed representation, independent of its URL suffix."""
    return page.get("engine") in FORMATS["pdf"].engines or page.get("content_scope") == "pdf_text_unverified"
