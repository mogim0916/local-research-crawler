"""Bounded EPUB 2/3 spine extraction without unpacking or remote resource access."""
from __future__ import annotations

from html import escape
import posixpath
import re
from urllib.parse import unquote, urlsplit

from lxml import etree

from ._html_markdown import MarkdownWriter
from .document_base import MAX_DOCUMENT_CHARS, MAX_DOCUMENT_PAGES, DocumentParseError, indexed_blocks, parse_range
from .html_encoding import declared_codec
from .xml_package import Package, bounded

_NCX = "application/x-dtbncx+xml"
_LIMITS = {1, 2, 114}         # codes of libxml2: an internal limit (depth), no memory (long text), a resource limit


def _local_path(package: Package, base: str, href: str) -> str:
    parts = urlsplit(href)
    decoded = unquote(parts.path)
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), decoded))
    if (parts.scheme or parts.netloc or not decoded or decoded.startswith("/") or "\\" in decoded or "\x00" in decoded
            or path in {".", ".."} or path.startswith("../") or re.match(r"^[A-Za-z]:", path)):
        raise package.error("external_or_invalid_path", "only resources inside the package are read.", "unsupported")
    return path


def _tag(node) -> str:
    return node.tag.rpartition("}")[2]


def _text(node) -> str:
    return "".join(node.itertext()).strip()


class _EpubConverter(MarkdownWriter):
    def convert_ruby(self, el, text, parent_tags):
        return etree.tostring(el, encoding="unicode", with_tail=False)

    def convert_math(self, el, text, parent_tags):
        return etree.tostring(el, encoding="unicode", with_tail=False)

    def convert_a(self, el, text, parent_tags):
        anchor = f'<a id="{escape(el.get("id"), quote=True)}"></a>' if el.get("id") else ""
        return anchor + super().convert_a(el, text, parent_tags)


def _page(package: Package, path: str):
    """The root of a page. It is read as browsers read it, because many books hold pages that are not quite XML."""
    data = package.markup(path)
    declared = re.match(rb"""\s*<\?xml[^>]*?encoding\s*=\s*["']([\w.-]+)["']""", data)
    encoding = "utf-16" if data[:2] in {b"\xff\xfe", b"\xfe\xff"} else declared and declared_codec(declared[1].decode("ascii"))
    text = data.decode(encoding or "utf-8", "replace")
    parser = etree.HTMLParser(remove_comments=True, remove_pis=True, encoding="utf-8")
    text = re.sub(r"^[\ufeff\s]*<\?xml[^>]*>", "", text)
    root = etree.fromstring(text.encode(), parser) if text.strip() else None
    if any(entry.type in _LIMITS for entry in parser.error_log):
        raise package.error("too_deep", "a page is nested too deeply or has too long a text.", "parser_limit")
    if root is None:
        root = etree.Element("html")
    for node in root.iter(etree.Element):
        node.tag = node.tag.rpartition(":")[2]
    return root


def _navigation(package: Package, path: str, pages: dict, media_type: str) -> list[dict]:
    if media_type == _NCX:
        points = []
        root = package.xml(path)
        for node in root.iter("{*}navPoint") if root is not None else ():
            label, target = next(node.iter("{*}text"), None), next(node.iter("{*}content"), None)
            points.append(("" if label is None else _text(label), "" if target is None else target.get("src", "")))
    else:
        page = pages[path] if path in pages else _page(package, path)
        points = [(_text(node), node.get("href")) for node in page.iter("a") if node.get("href")]
    # An address that is only a fragment refers to the navigation document itself.
    return [{"title": title, "path": path if target.startswith("#") else _local_path(package, path, target), "href": target}
            for title, target in points if target]


def _chapter(root, path: str) -> tuple[str, str]:
    etree.strip_elements(root, "script", "style", with_tail=False)
    title_node = next(root.iter("h1", "h2", "title"), None)
    title = _text(title_node) if title_node is not None else path
    body = next(root.iter("body"), root)
    for note in body.iter(etree.Element):
        if note.get("id") and {"footnote", "endnote"} & set(note.get("epub:type", "").split()):
            anchor = etree.Element("a", id=note.get("id"))
            anchor.tail, note.text = note.text, None
            note.insert(0, anchor)
    return title, _EpubConverter(escape_underscores=False).convert(body).strip()


def _check_encryption(package: Package, content: set[str], fonts: set[str]) -> None:
    """Scrambled fonts do not matter to the text; anything else that is encrypted does."""
    root = package.xml("META-INF/encryption.xml")
    if root is None:
        return
    entries = list(root.iter("{*}EncryptedData"))
    for entry in entries:
        algorithms = [node.get("Algorithm") for node in entry.iter("{*}EncryptionMethod")]
        paths = {_local_path(package, "", node.get("URI", "")) for node in entry.iter("{*}CipherReference")}
        if (len(algorithms) != 1 or not paths or algorithms[0] not in {
                "http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"} or paths & content or paths - fonts):
            entries = []
            break
    if not entries:
        raise DocumentParseError("drm_or_encrypted_unsupported: only font obfuscation is supported.",
                                 code="encrypted_document")


@bounded("epub")
def parse_epub(content: bytes, *, chapters: str | None = None) -> dict:
    package = Package(content, "epub", sealed=True)
    if "mimetype" not in package or package.read("mimetype").strip() != b"application/epub+zip":
        raise package.error("invalid_package", "the input is no EPUB package.", "unsupported")
    container = package.xml("META-INF/container.xml")
    opf_path = next((node.get("full-path") for node in container.iter("{*}rootfile")
                     if node.get("media-type") == "application/oebps-package+xml"), "") if container is not None else ""
    if not opf_path or (opf := package.xml(opf_path := _local_path(package, "", opf_path))) is None:
        raise package.error("invalid_package", "no OPF rootfile.", "unsupported")
    manifest = {}
    for item in opf.iter("{*}item"):
        identity = item.get("id")
        if not identity or identity in manifest:
            raise package.error("invalid_package", "duplicate or missing manifest id.", "unsupported")
        manifest[identity] = {"path": item.get("href", ""), "media_type": item.get("media-type"),
                              "properties": item.get("properties", "").split()}
    spine = []
    for node in opf.iter("{*}itemref"):
        item = manifest.get(node.get("idref"))
        if not item or item["media_type"] not in {"application/xhtml+xml", "text/html"}:
            raise package.error("unsupported_spine", "the spine must contain internal XHTML.", "unsupported")
        path = _local_path(package, opf_path, item["path"])
        if path not in package:
            raise package.error("invalid_package", "missing manifest resource.", "unsupported")
        spine.append(item | {"path": path, "linear": node.get("linear", "yes")})
    if not spine or len(spine) > MAX_DOCUMENT_PAGES:
        raise package.error("invalid_spine", f"expected 1-{MAX_DOCUMENT_PAGES} chapters.", "unsupported")
    _check_encryption(package, {item["path"] for item in spine}, {
        _local_path(package, opf_path, item["path"]) for item in manifest.values()
        if "font" in (item["media_type"] or "") or item["path"].endswith((".otf", ".ttf", ".woff"))})
    metadata: dict[str, list[str]] = {}
    for node in opf.iter("{http://purl.org/dc/elements/1.1/}*"):
        metadata.setdefault(_tag(node), []).append(_text(node))

    count = len(spine)
    first, last, _, clipped = parse_range(chapters or f"1-{min(count, 300)}", count)
    navigation = {_local_path(package, opf_path, item["path"]): item["media_type"] for item in manifest.values()
                  if "nav" in item["properties"] or item["media_type"] == _NCX}
    toc_pages: dict = {}
    # A page that stands in the spine more than once is converted once, but counts in the output every time.
    converted: dict[str, tuple[str, str]] = {}
    blocks, records, output, body_chars = {}, [], 0, 0
    for number in range(first, last + 1):
        item = spine[number - 1]
        path = item["path"]
        if path not in converted:
            page = _page(package, path)
            if path in navigation:
                toc_pages[path] = page
            converted[path] = _chapter(page, path)
        title, text = converted[path]
        block = f"## [Chapter {number}] {title}\n\n" + ("[linear=no]\n\n" if item["linear"] == "no" else "") + text
        if output + len(block) > MAX_DOCUMENT_CHARS - 128:
            if not blocks:
                raise DocumentParseError("document_output_limit: chapter exceeds extraction limit.", code="parser_limit")
            last = number - 1
            break
        output += len(block) + 2
        body_chars += len(text)
        blocks[str(number)] = block
        records.append({"number": number, "title": title, **item})
    if not body_chars:
        raise DocumentParseError("EPUB has no extractable text.", code="empty")
    toc = [entry for path, media_type in navigation.items() if path in package
           for entry in _navigation(package, path, toc_pages, media_type)]
    markdown, index = indexed_blocks(blocks, count, kind="Chapter")
    complete = len(blocks) == count
    window = str(first) if first == last else f"{first}-{last}"
    return {"markdown": markdown, "engine": "epub", "title": (metadata.get("title") or [""])[0],
            "authors": metadata.get("creator", []), "published_at": None,
            "document_date": (metadata.get("date") or [None])[0], "epub_metadata": metadata,
            "title_provenance": "EPUB OPF dc:title", "author_provenance": "EPUB OPF dc:creator",
            "chapter_count": count, "chapter_index": index, "chapters": records, "toc": toc,
            "chapter_window": window, "windows": [window],
            "coverage": {"status": "complete" if complete else "partial", "extracted": len(blocks),
                         "total": count, "ratio": round(len(blocks) / count, 6)},
            "next_chapters": f"{last + 1}-{min(last + 300, count)}" if last < count else None,
            "full_text": False if not complete else None,
            "content_scope": "epub_text_unverified", "quality": {
                "status": "needs_review", "model_reviewed": False, "text_fidelity_verified": False, "body_usable": None},
            "warnings": ["EPUB spine order preserved; images are references and ruby is retained as HTML. "
                         "Visual layout, formulas and character fidelity have not been verified."]
                        + (["Requested chapter range was clipped to chapter_count."] if clipped else [])}
