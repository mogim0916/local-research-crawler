"""Every document format the crawler opens: how it is recognised and who reads it. A new format is one new row."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec


@dataclass(frozen=True, slots=True)
class DocumentFormat:
    name: str                      # also the suffix without its dot
    parser: str                    # "module:function", imported when the first such document arrives
    mimes: tuple[str, ...]
    select: str = ""               # the range its parser understands: "pages" or "chapters"
    needs: tuple[str, ...] = ()    # optional packages; without them the format counts as unsupported
    aliases: tuple[str, ...] = ()  # other suffixes with the same content, for example "docm"

    def available(self) -> bool:
        return all(find_spec(name) is not None for name in self.needs)

    def load(self):
        module, function = self.parser.split(":")
        return getattr(import_module("." + module, __package__), function)


_ALL = (
    DocumentFormat("pdf", "documents:_parse_pdf", ("application/pdf",), select="pages"),
    DocumentFormat("docx", "documents:_parse_docx",
                   ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",)),
    DocumentFormat("epub", "epub:parse_epub", ("application/epub+zip",), select="chapters"),
    DocumentFormat("hwpx", "hwpx:parse_hwpx", ("application/hwp+zip", "application/vnd.hancom.hwpx")),
)
FORMATS = {item.name: item for item in _ALL if item.available()}
MIME_NAMES = {mime: item.name for item in FORMATS.values() for mime in item.mimes}
# With the dot, as they stand at the end of a URL or a file name.
SUFFIXES = tuple("." + name for item in FORMATS.values() for name in (item.name, *item.aliases))
SUFFIX_TEXT = "/".join(SUFFIXES)
