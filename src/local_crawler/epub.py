"""Bounded EPUB 2/3 spine extraction without unpacking or remote resource access."""
from __future__ import annotations

from io import BytesIO
from html import escape
import posixpath
import re
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException
from bs4 import BeautifulSoup

from .document_base import MAX_DOCUMENT_CHARS, DocumentParseError, indexed_blocks, parse_range
from ._html_markdown import _SourceMarkdownConverter
from .zip_safety import UnsafeZipError, validate_zip

_EPUB = "http://www.idpf.org/2007/ops"


def is_epub(content: bytes, mime: str | None = None) -> bool:
    if mime and mime.split(";", 1)[0].strip().lower() == "application/epub+zip":
        return True
    try:
        with ZipFile(BytesIO(content)) as archive:
            infos = archive.infolist()
            return bool(infos and infos[0].filename == "mimetype" and infos[0].file_size < 100
                        and archive.read(infos[0]) == b"application/epub+zip")
    except (BadZipFile, OSError, RuntimeError):
        return False


def _local_path(base: str, href: str) -> str:
    parts = urlsplit(href)
    decoded = unquote(parts.path)
    if parts.scheme or parts.netloc or not decoded or decoded.startswith("/") or "\\" in decoded or "\x00" in decoded:
        raise DocumentParseError("epub_external_or_invalid_path: only internal package resources are supported.",
            code="unsupported")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), decoded))
    if path in {".", ".."} or path.startswith("../") or re.match(r"^[A-Za-z]:", path):
        raise DocumentParseError("epub_external_or_invalid_path: resource leaves the package.", code="unsupported")
    return path


def _xml(archive: ZipFile, name: str):
    try:
        data = archive.read(name)
        return ET.fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (KeyError, ET.ParseError, DefusedXmlException) as exc:
        raise DocumentParseError("epub_invalid_xml: missing, unsafe or malformed package XML.",
            code="unsupported") from exc


def _tag(node) -> str:
    return node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""


def _text(node) -> str:
    return "".join(node.itertext()).strip()


class _EpubConverter(_SourceMarkdownConverter):
    def convert_ruby(self, el, text, parent_tags):
        return str(el)

    def convert_math(self, el, text, parent_tags):
        return str(el)

    def convert_a(self, el, text, parent_tags):
        anchor = f'<a id="{escape(el["id"], quote=True)}"></a>' if el.get("id") else ""
        return anchor + super().convert_a(el, text, parent_tags)


def _navigation(nav, base: str) -> list[dict]:
    toc = []
    for node in nav.iter():
        if _tag(node) == "a" and node.get("href"):
            target = node.get("href")
            # Fragment-only nav entries refer to the nav document itself.
            path = _local_path(base, target) if not target.startswith("#") else base
            toc.append({"title": _text(node), "path": path, "href": target})
        elif _tag(node) == "navPoint":
            label = next((n for n in node.iter() if _tag(n) == "text"), None)
            target = next((n.get("src") for n in node.iter() if _tag(n) == "content"), None)
            if target:
                toc.append({"title": _text(label) if label is not None else "",
                            "path": _local_path(base, target), "href": target})
    return toc


def _chapter(root, path: str) -> tuple[str, str]:
    # ElementTree assigns ns0 prefixes; remove element namespaces structurally.
    for node in root.iter():
        if isinstance(node.tag, str):
            node.tag = _tag(node)
        for key in list(node.attrib):
            if key.startswith("{" + _EPUB + "}"):
                node.attrib["epub:" + key.split("}", 1)[1]] = node.attrib.pop(key)
    markup = ET.tostring(root, encoding="unicode")
    soup = BeautifulSoup(markup, "html.parser")
    for node in soup.find_all(["script", "style"]):
        node.decompose()
    title_node = soup.find(["h1", "h2", "title"])
    title = title_node.get_text().strip() if title_node else path
    body = soup.find("body") or soup
    for note in body.find_all(attrs={"epub:type": lambda value: value and
                                    bool({"footnote", "endnote"} & set(value.split()))}):
        if note.get("id"):
            anchor = soup.new_tag("a", id=note["id"])
            note.insert(0, anchor)
    markdown = _EpubConverter(heading_style="ATX", bullets="-", escape_underscores=False).convert(str(body)).strip()
    return title, markdown


def parse_epub(content: bytes, *, chapters: str | None = None) -> dict:
    try:
        with ZipFile(BytesIO(content)) as archive:
            names = validate_zip(archive)
            if "mimetype" not in names or archive.read("mimetype") != b"application/epub+zip":
                raise DocumentParseError("Input is not an EPUB package.", code="unsupported")
            container = _xml(archive, "META-INF/container.xml")
            roots = [n.get("full-path") for n in container.iter() if _tag(n) == "rootfile"
                     and n.get("media-type") == "application/oebps-package+xml"]
            if not roots or not roots[0]:
                raise DocumentParseError("epub_invalid_package: no OPF rootfile.", code="unsupported")
            opf_path = _local_path("", roots[0])
            opf = _xml(archive, opf_path)
            manifest = {}
            for item in opf.iter():
                if _tag(item) != "item":
                    continue
                identity = item.get("id")
                if not identity or identity in manifest:
                    raise DocumentParseError("epub_invalid_package: duplicate or missing manifest id.",
                        code="unsupported")
                path = _local_path(opf_path, item.get("href", ""))
                if path not in names:
                    raise DocumentParseError("epub_invalid_package: missing manifest resource.", code="unsupported")
                manifest[identity] = {"path": path, "media_type": item.get("media-type"),
                                      "properties": item.get("properties", "").split()}
            spine = []
            for node in opf.iter():
                if _tag(node) == "itemref":
                    item = manifest.get(node.get("idref"))
                    if not item or item["media_type"] not in {"application/xhtml+xml", "text/html"}:
                        raise DocumentParseError("epub_unsupported_spine: spine must contain internal XHTML.",
                            code="unsupported")
                    spine.append(item | {"linear": node.get("linear", "yes")})
            if not spine or len(spine) > 3000:
                raise DocumentParseError("epub_invalid_spine: expected 1-3000 chapters.", code="unsupported")
            if "META-INF/encryption.xml" in names:
                encryption = _xml(archive, "META-INF/encryption.xml")
                content_paths = {item["path"] for item in spine}
                font_paths = {item["path"] for item in manifest.values()
                              if "font" in (item["media_type"] or "") or item["path"].endswith((".otf", ".ttf", ".woff"))}
                encrypted = [node for node in encryption.iter() if _tag(node) == "EncryptedData"]
                if not encrypted:
                    raise DocumentParseError("drm_or_encrypted_unsupported: unknown encryption declaration.",
                        code="encrypted_document")
                for entry in encrypted:
                    algorithms = [node.get("Algorithm") for node in entry.iter() if _tag(node) == "EncryptionMethod"]
                    references = [node.get("URI", "") for node in entry.iter() if _tag(node) == "CipherReference"]
                    if (len(algorithms) != 1 or not references or algorithms[0] not in {
                            "http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}):
                        raise DocumentParseError("drm_or_encrypted_unsupported: only font obfuscation is supported.",
                            code="encrypted_document")
                    for reference in references:
                        path = _local_path("", reference)
                        if path in content_paths or path not in font_paths:
                            raise DocumentParseError("drm_or_encrypted_unsupported: encrypted content is unsupported.",
                                code="encrypted_document")
            metadata = {}
            for node in opf.iter():
                if node.tag.startswith("{http://purl.org/dc/elements/1.1/}"):
                    metadata.setdefault(_tag(node), []).append(_text(node))
            count = len(spine)
            first, last, normalized, clipped = parse_range(chapters or f"1-{min(count, 300)}", count)
            nav_paths = dict.fromkeys(item["path"] for item in manifest.values()
                                      if "nav" in item["properties"] or item["media_type"] == "application/x-dtbncx+xml")
            navigation = {}
            # Cache converted text within this window only. Every spine occurrence
            # still contributes its own chapter header, linear flag and output cost.
            converted = {}
            blocks, records, output, body_chars = {}, [], 0, 0
            for number in range(first, last + 1):
                item = spine[number - 1]
                path = item["path"]
                if path not in converted:
                    root = _xml(archive, path)
                    if path in nav_paths:
                        navigation[path] = _navigation(root, path)
                    converted[path] = _chapter(root, path)
                    del root
                title, text = converted[path]
                block = f"## [Chapter {number}] {title}\n\n" + ("[linear=no]\n\n" if item["linear"] == "no" else "") + text
                if output + len(block) > MAX_DOCUMENT_CHARS - 128:
                    if not blocks:
                        raise DocumentParseError("document_output_limit: chapter exceeds extraction limit.",
                            code="parser_limit")
                    last = number - 1
                    break
                output += len(block) + 2
                body_chars += len(text.strip())
                blocks[str(number)] = block
                records.append({"number": number, "title": title, **item})
            # Preserve manifest order even if the navigation document was in the spine.
            toc = []
            for path in nav_paths:
                toc.extend(navigation[path] if path in navigation else _navigation(_xml(archive, path), path))
            markdown, index = indexed_blocks(blocks, count, kind="Chapter")
            if not body_chars:
                raise DocumentParseError("EPUB has no extractable text.", code="empty")
            complete = len(blocks) == count
            return {"markdown": markdown, "engine": "epub", "title": (metadata.get("title") or [""])[0],
                    "authors": metadata.get("creator", []), "published_at": None,
                    "document_date": (metadata.get("date") or [None])[0], "epub_metadata": metadata,
                    "title_provenance": "EPUB OPF dc:title", "author_provenance": "EPUB OPF dc:creator",
                    "chapter_count": count, "chapter_index": index, "chapters": records, "toc": toc,
                    "chapter_window": str(first) if first == last else f"{first}-{last}",
                    "windows": [str(first) if first == last else f"{first}-{last}"],
                    "coverage": {"status": "complete" if complete else "partial", "extracted": len(blocks),
                                 "total": count, "ratio": round(len(blocks) / count, 6)},
                    "next_chapters": f"{last+1}-{min(last+300, count)}" if last < count else None,
                    "full_text": False if not complete else None,
                    "content_scope": "epub_text_unverified", "quality": {"status": "needs_review",
                        "model_reviewed": False, "text_fidelity_verified": False, "body_usable": None},
                    "warnings": ["EPUB spine order preserved; images are references and ruby is retained as HTML. "
                                 "Visual layout, formulas and character fidelity have not been verified."]
                                + (["Requested chapter range was clipped to chapter_count."] if clipped else [])}
    except (BadZipFile, UnsafeZipError, DefusedXmlException, ET.ParseError, RuntimeError) as exc:
        code = exc.code if isinstance(exc, UnsafeZipError) else "unsupported"
        raise DocumentParseError("epub_unsafe_or_invalid: " + str(exc), code=code) from exc
