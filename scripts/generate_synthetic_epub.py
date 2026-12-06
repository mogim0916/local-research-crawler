"""Build small, deterministic, wholly synthetic EPUB2/EPUB3 fixtures."""
from io import BytesIO
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED


def make_epub(*, version: int = 3, chapters: int = 3, texts: list[str] | None = None,
              extra: dict[str, bytes] | None = None, linear_no: int | None = None) -> bytes:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        archive.writestr("META-INF/container.xml", '''<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>''')
        manifest, spine = [], []
        for number in range(1, chapters + 1):
            manifest.append(f'<item id="c{number}" href="text/c{number}.xhtml" media-type="application/xhtml+xml"/>')
            linear = ' linear="no"' if number == linear_no else ''
            spine.append(f'<itemref idref="c{number}"{linear}/>')
            text = texts[number - 1] if texts else f"<p>Original chapter {number}: x = 1.25; NOT 12.5.</p>"
            archive.writestr(f"OPS/text/c{number}.xhtml", f'''<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Chapter {number}</title></head><body><h1>Chapter {number}</h1>{text}</body></html>''', compress_type=ZIP_DEFLATED)
        if version == 3:
            manifest.append('<item id="nav" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>')
            links = ''.join(f'<li><a href="text/c{i}.xhtml">Chapter {i}</a></li>' for i in range(1, chapters + 1))
            archive.writestr("OPS/nav.xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml"><body><nav><ol>{links}</ol></nav></body></html>')
        else:
            manifest.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
            entries = ''.join(f'<navPoint id="n{i}"><navLabel><text>Chapter {i}</text></navLabel><content src="text/c{i}.xhtml"/></navPoint>' for i in range(1, chapters + 1))
            archive.writestr("OPS/toc.ncx", f'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>{entries}</navMap></ncx>')
        archive.writestr("OPS/book.opf", f'''<package xmlns="http://www.idpf.org/2007/opf" version="{version}.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>합성 EPUB {version}</dc:title><dc:creator>Fixture Author</dc:creator><dc:language>ko</dc:language><dc:identifier>urn:test:epub</dc:identifier><dc:date>2026</dc:date><dc:publisher>Synthetic</dc:publisher></metadata><manifest>{''.join(manifest)}</manifest><spine>{''.join(spine)}</spine></package>''')
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return stream.getvalue()


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--version", type=int, choices=(2, 3), default=3)
    parser.add_argument("--chapters", type=int, default=3)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists; refusing to overwrite.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(make_epub(version=args.version, chapters=args.chapters))
