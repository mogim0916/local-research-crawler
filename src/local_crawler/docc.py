"""Bounded extraction of Apple's public DocC render JSON; no network or execution.

Format/routing evidence: swiftlang/swift-docc RenderNode.swift and
Content/RenderBlockContent.swift; swiftlang/swift-docc-render src/utils/data.js.
Only explicit reference ``url`` fields become links, never doc:// identifiers.
"""

from __future__ import annotations

from html import escape
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from .errors import CrawlerError

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_NODES = 100_000
MAX_DEPTH = 64
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
DOCC_SCOPE = "https://developer.apple.com/tutorials/data/documentation/"


def is_docc_url(url: str) -> bool:
    """Exact public Apple render-data namespace, without ambiguous encodings."""
    try:
        parts = urlsplit(url)
        path = parts.path
        for _ in range(5):
            decoded = unquote(path)
            if decoded == path:
                break
            path = decoded
        else:
            return False
        return (parts.scheme == "https" and parts.netloc == "developer.apple.com"
                and not parts.query and not parts.fragment
                and path.startswith("/tutorials/data/documentation/")
                and path.endswith(".json") and not path.endswith("/.json")
                and not any(p in {"", ".", ".."} for p in path.split("/")[1:])
                and "\\" not in path and "%" not in path
                and not any(ord(c) < 32 or ord(c) == 127 for c in url)
                and not re.search(r"%2f|%5c", parts.path, re.I))
    except (ValueError, TypeError):
        return False


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CrawlerError(diagnostic="docc_duplicate_key", code="unsupported_format")
        result[key] = value
    return result


def _check_tree(root):
    stack, count = [(root, 0)], 0
    while stack:
        value, depth = stack.pop()
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH:
            raise CrawlerError(diagnostic="docc_structure_limit", code="parser_limit")
        if isinstance(value, str):
            if "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
                raise CrawlerError(diagnostic="docc_invalid_text", code="unsupported_format")
        elif isinstance(value, dict):
            stack.extend((v, depth + 1) for pair in value.items() for v in pair)
        elif isinstance(value, list):
            stack.extend((v, depth + 1) for v in value)


def _fence(text: str, syntax: str = "", *, html_mode=False) -> str:
    if html_mode:
        return "<pre><code>" + escape(text, quote=False) + "</code></pre>"
    delimiter = "`" * max(3, 1 + max((len(x) for x in re.findall(r"`+", text)), default=0))
    # Syntax is presentation metadata, never code; do not put arbitrary text on
    # the fence opening line. The raw JSON remains the authoritative source.
    language = syntax if isinstance(syntax, str) and re.fullmatch(r"[\w+#.-]{0,64}", syntax) else ""
    return delimiter + language + "\n" + text + "\n" + delimiter + "\n\n"


class _Renderer:
    def __init__(self, root, url):
        self.refs = root.get("references", {})
        self.url = url
        self.warnings = []
        self.links = []
        self.resources = []
        self._link_keys = set()
        self.generated_bytes = 0

    def cap(self, text):
        self.generated_bytes += len(text.encode("utf-8"))
        # Counts intermediate strings too, preventing repeated-reference output
        # amplification before the final serialized-result limit is checked.
        if self.generated_bytes > MAX_OUTPUT_BYTES * 4:
            raise CrawlerError(diagnostic="docc_output_limit", code="parser_limit")
        return text

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def raw(self, value, html_mode=False):
        self.warn("docc_unsupported_content_retained_as_json")
        return _fence(json.dumps(value, ensure_ascii=False, indent=2), "json", html_mode=html_mode)

    def explicit_url(self, raw, source_path, *, resource=False, title=""):
        if not isinstance(raw, str) or not raw or any(ord(c) < 32 for c in raw):
            self.warn("docc_invalid_reference_url")
            return None
        try:
            resolved = urljoin(self.url, raw)
            parts = urlsplit(resolved)
            if parts.scheme not in {"https", "http"} or not parts.hostname or parts.username or parts.password:
                raise ValueError
            _ = parts.port
        except ValueError:
            self.warn("docc_invalid_reference_url")
            return None
        key = (source_path, raw)
        if key not in self._link_keys:
            self._link_keys.add(key)
            record = {"url": resolved, "source_url": raw, "source_path": source_path, "title": title}
            (self.resources if resource else self.links).append(record)
        return resolved

    def reference(self, node, html_mode=False):
        identifier = node.get("identifier")
        ref = self.refs.get(identifier, {}) if isinstance(identifier, str) else {}
        if not isinstance(ref, dict):
            return self.raw(node, html_mode)
        if isinstance(node.get("overridingTitleInlineContent"), list):
            label = self.inline(node["overridingTitleInlineContent"], html_mode)
        else:
            label = escape(str(node.get("overridingTitle") or ref.get("title") or identifier or ""), quote=False)
        raw_url = ref.get("url")
        href = self.explicit_url(raw_url, "references/" + str(identifier) + "/url", title=ref.get("title", "")) if raw_url else None
        if not href:
            self.warn("docc_unresolved_reference")
            return label
        # HTML links avoid Markdown destination ambiguity in symbol names such
        # as print(_:separator:terminator:) and authored titles containing ].
        return self.cap('<a href="' + escape(href, quote=True) + '">' + label + "</a>")

    def inline(self, nodes, html_mode=False):
        if not isinstance(nodes, list):
            return self.raw(nodes, html_mode)
        result = []
        for node in nodes:
            if not isinstance(node, dict):
                result.append(self.raw(node, html_mode))
                continue
            kind = node.get("type")
            if not isinstance(kind, str):
                result.append(self.raw(node, html_mode))
                continue
            if kind == "text" and isinstance(node.get("text"), str):
                result.append(escape(node["text"], quote=False))
            elif kind == "codeVoice" and isinstance(node.get("code"), str):
                result.append("<code>" + escape(node["code"], quote=False) + "</code>")
            elif kind in {"emphasis", "strong", "strikethrough", "newTerm", "subscript", "superscript"}:
                tag = {"emphasis": "em", "strong": "strong", "strikethrough": "del", "newTerm": "em", "subscript": "sub", "superscript": "sup"}[kind]
                result.append("<" + tag + ">" + self.inline(node.get("inlineContent", []), html_mode) + "</" + tag + ">")
            elif kind == "reference":
                result.append(self.reference(node, html_mode))
            elif kind == "image":
                self.warn("docc_media_not_extracted")
                identifier = node.get("identifier")
                ref = self.refs.get(identifier, {}) if isinstance(identifier, str) else {}
                result.append(escape(str(ref.get("alt", "")), quote=False) if isinstance(ref, dict) else "")
            else:
                result.append(self.raw(node, html_mode))
        return self.cap("".join(result))

    def blocks(self, nodes, html_mode=False):
        if not isinstance(nodes, list):
            return self.raw(nodes, html_mode)
        result = []
        for node in nodes:
            result.append(self.cap(self.block(node, html_mode)))
        return "".join(result)

    def table(self, node):
        rows, extra = node.get("rows"), node.get("extendedData", {})
        if not isinstance(rows, list) or not isinstance(extra, dict):
            return self.raw(node)
        out = ["<table>\n"]
        for r, row in enumerate(rows):
            if not isinstance(row, list):
                return self.raw(node)
            out.append("<tr>")
            for c, cell in enumerate(row):
                span = extra.get(f"{r}_{c}", {})
                if not isinstance(span, dict):
                    return self.raw(node)
                colspan, rowspan = span.get("colspan", 1), span.get("rowspan", 1)
                if any(type(v) is not int or not 0 <= v <= MAX_NODES for v in (colspan, rowspan)):
                    return self.raw(node)
                if not colspan or not rowspan:
                    if cell:
                        # Do not silently discard authored text in a covered cell.
                        return self.raw(node)
                    continue
                header = node.get("header", "none")
                if not isinstance(header, str):
                    return self.raw(node)
                tag = "th" if ((r == 0 and header in {"row", "both"}) or (c == 0 and header in {"column", "both"})) else "td"
                attrs = (f' colspan="{colspan}"' if colspan != 1 else "") + (f' rowspan="{rowspan}"' if rowspan != 1 else "")
                out.append("<" + tag + attrs + ">" + self.blocks(cell, True) + "</" + tag + ">")
            out.append("</tr>\n")
        out.append("</table>\n\n")
        return "".join(out)

    def block(self, node, html_mode=False):
        if not isinstance(node, dict):
            return self.raw(node, html_mode)
        kind = node.get("type")
        if not isinstance(kind, str):
            return self.raw(node, html_mode)
        if kind in {"paragraph", "small"}:
            text = self.inline(node.get("inlineContent", []), html_mode)
            return "<p>" + text + "</p>" if html_mode else text + "\n\n"
        if kind == "heading" and isinstance(node.get("text"), str):
            level = node.get("level", 2)
            if type(level) is not int or not 1 <= level <= 6:
                return self.raw(node, html_mode)
            text = escape(node["text"], quote=False)
            return f"<h{level}>{text}</h{level}>" if html_mode else "#" * level + " " + text + "\n\n"
        if kind == "codeListing":
            code = node.get("code")
            if not isinstance(code, list) or not all(isinstance(line, str) for line in code):
                return self.raw(node, html_mode)
            return _fence("\n".join(code), node.get("syntax") or "", html_mode=html_mode)
        if kind in {"orderedList", "unorderedList"}:
            items = node.get("items", [])
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                return self.raw(node, html_mode)
            start = node.get("start", 1)
            if type(start) is not int or start < 0:
                return self.raw(node, html_mode)
            if html_mode:
                tag = "ol" if kind == "orderedList" else "ul"
                attr = f' start="{start}"' if tag == "ol" else ""
                return "<" + tag + attr + ">" + "".join("<li>" + self.blocks(i.get("content", []), True) + "</li>" for i in items) + "</" + tag + ">"
            output = []
            for index, item in enumerate(items):
                text = self.blocks(item.get("content", [])).rstrip("\n")
                marker = f"{start + index}. " if kind == "orderedList" else "- "
                if "checked" in item:
                    marker += "[x] " if item["checked"] else "[ ] "
                output.append(marker + text.replace("\n", "\n" + " " * len(marker)) + "\n")
            return "".join(output) + "\n"
        if kind == "aside":
            name = escape(str(node.get("name", node.get("style", ""))), quote=False)
            content = self.blocks(node.get("content", []), html_mode)
            return "<blockquote><p>" + name + "</p>" + content + "</blockquote>" if html_mode else "> " + name + "\n> " + content.rstrip("\n").replace("\n", "\n> ") + "\n\n"
        if kind == "table":
            return self.table(node)
        if kind == "thematicBreak":
            return "<hr>" if html_mode else "---\n\n"
        if kind == "links" and isinstance(node.get("items"), list):
            return "\n".join(self.reference({"identifier": i}, html_mode) for i in node["items"]) + "\n\n"
        # Unsupported authored nodes remain in order, with all of their values.
        return self.raw(node, html_mode)

    def section(self, node):
        if not isinstance(node, dict):
            return self.raw(node)
        kind = node.get("kind")
        if kind is not None and not isinstance(kind, str):
            return self.raw(node)
        if kind == "content":
            return self.blocks(node.get("content", []))
        if kind == "declarations":
            output = []
            declarations = node.get("declarations")
            if not isinstance(declarations, list):
                return self.raw(node)
            for declaration in declarations:
                if not isinstance(declaration, dict) or not isinstance(declaration.get("tokens"), list):
                    return self.raw(node)
                tokens = declaration["tokens"]
                if not all(isinstance(t, dict) and isinstance(t.get("text"), str) for t in tokens):
                    return self.raw(node)
                languages = declaration.get("languages", [])
                syntax = languages[0] if isinstance(languages, list) and languages and isinstance(languages[0], str) else ""
                output.append(_fence("".join(t["text"] for t in tokens), syntax))
            return "".join(output)
        if kind == "parameters":
            parameters = node.get("parameters")
            if not isinstance(parameters, list) or not all(isinstance(p, dict) and isinstance(p.get("name"), str) for p in parameters):
                return self.raw(node)
            return "## Parameters\n\n" + "".join("### " + escape(p["name"], quote=False) + "\n\n" + self.blocks(p.get("content", [])) for p in parameters)
        # Task-group sections have no kind, only explicit identifiers and title.
        if isinstance(node.get("identifiers"), list):
            title = escape(str(node.get("title", "")), quote=False)
            return ("## " + title + "\n\n" if title else "") + "".join("- " + self.reference({"identifier": identifier}) + "\n" for identifier in node["identifiers"]) + "\n"
        return self.raw(node)


def parse_docc(content: bytes, url: str) -> dict:
    """Extract one known public render JSON or raise ``ValueError``.

    The source bytes remain authoritative. Unsupported nodes are preserved as
    literal JSON and lower quality; no alternate language patches are applied.
    No claim about scientific accuracy, downloaded assets or linked pages.
    """
    if not is_docc_url(url):
        raise CrawlerError(diagnostic="docc_url_out_of_scope", code="unsupported_format")
    if not isinstance(content, bytes) or len(content) > MAX_INPUT_BYTES:
        raise CrawlerError(diagnostic="docc_input_limit", code="parser_limit")
    try:
        root = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(
                              CrawlerError(diagnostic="docc_invalid_number", code="unsupported_format")))
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise CrawlerError(diagnostic="docc_invalid_json", code="unsupported_format") from None
    _check_tree(root)
    if (not isinstance(root, dict) or not isinstance(root.get("metadata"), dict)
            or not isinstance(root["metadata"].get("title"), str) or not root["metadata"]["title"].strip()
            or not isinstance(root.get("identifier"), dict)
            or not isinstance(root["identifier"].get("url"), str)
            or not root["identifier"]["url"].startswith("doc://")
            or not isinstance(root["identifier"].get("interfaceLanguage"), str)
            or not isinstance(root.get("kind"), str)
            or root["kind"] not in {"symbol", "article", "tutorial", "project", "section", "overview"}
            or not isinstance(root.get("schemaVersion"), dict)
            or not any(isinstance(root.get(key), list) for key in ("sections", "primaryContentSections"))
            or not isinstance(root.get("references", {}), dict)):
        raise CrawlerError(diagnostic="docc_invalid_render_node", code="unsupported_format")
    renderer = _Renderer(root, url)
    version = root["schemaVersion"]
    if version.get("major") != 0 or version.get("minor") != 3:
        renderer.warn("docc_unrecognized_schema_version")
    if root.get("variantOverrides"):
        renderer.warn("docc_default_language_only_variant_overrides_not_applied")
    title = root["metadata"]["title"]
    chunks = ["# " + escape(title, quote=False) + "\n\n"]
    if "abstract" in root:
        chunks.append(renderer.inline(root["abstract"]) + "\n\n")
    for key in ("deprecationSummary", "downloadNotAvailableSummary"):
        if key in root:
            chunks.append(renderer.blocks(root[key]))
    for key in ("primaryContentSections", "sections", "topicSections", "relationshipSections", "defaultImplementationsSections", "seeAlsoSections"):
        if key in root:
            if not isinstance(root[key], list):
                chunks.append(renderer.raw(root[key]))
                continue
            chunks.extend(renderer.cap(renderer.section(section)) for section in root[key])
    for identifier, ref in renderer.refs.items():
        if not isinstance(ref, dict):
            renderer.warn("docc_invalid_reference")
            continue
        resource = ref.get("type") in {"image", "video", "download", "file"}
        if ref.get("url"):
            renderer.explicit_url(ref["url"], "references/" + identifier + "/url", resource=resource, title=ref.get("title", ""))
        if resource:
            variants = ref.get("variants", [])
            if not isinstance(variants, list):
                renderer.warn("docc_invalid_reference")
                continue
            for index, variant in enumerate(variants):
                if isinstance(variant, dict) and variant.get("url"):
                    renderer.explicit_url(variant["url"], f"references/{identifier}/variants/{index}/url", resource=True, title=ref.get("alt", ""))
    markdown = "".join(chunks)
    if len(markdown.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise CrawlerError(diagnostic="docc_output_limit", code="parser_limit")
    # A title/abstract-only render node is a preview, never a full text result.
    body_sections = root.get("primaryContentSections", []) + root.get("sections", []) if (
        isinstance(root.get("primaryContentSections", []), list)
        and isinstance(root.get("sections", []), list)) else []
    if not any(isinstance(section, dict) and any(section.get(key) for key in (
            "content", "declarations", "parameters")) for section in body_sections):
        renderer.warn("docc_no_body_sections")
    limited = bool(renderer.warnings)
    result = {"url": url, "title": title, "markdown": markdown, "engine": "apple-docc",
            "representation": "docc-json-extracted", "authors": [], "published_at": None,
            "links": renderer.links, "resources": renderer.resources,
            "warnings": renderer.warnings,
            "quality": {"status": "limited" if limited else "extracted", "model_reviewed": False,
                        "source_layout_verified": False},
            "full_text": not limited, "source_identifier": root["identifier"]["url"],
            "interface_language": root["identifier"]["interfaceLanguage"]}
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise CrawlerError(diagnostic="docc_output_limit", code="parser_limit")
    return result
