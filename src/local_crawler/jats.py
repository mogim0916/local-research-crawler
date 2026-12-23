"""Bounded JATS article extraction with explicit body and metadata provenance.

This module does not download assets, load DTDs, expand entities, perform OCR,
or infer publication dates from acceptance history. It preserves structured
source content; it does not validate the scientific meaning of figures/math.
"""

from __future__ import annotations

import calendar
import hashlib
import io
import ipaddress
import json
import re
from datetime import date, datetime
from html import escape
from unicodedata import category
from urllib.parse import quote, unquote, urljoin, urlsplit

from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException
from lxml import etree

from .errors import CrawlerError
from .network import normalize_url

MAX_INPUT_BYTES = 10 * 1024 * 1024
MAX_XML_NODES = 100_000
MAX_XML_DEPTH = 128
MAX_OUTPUT_CHARS = 2_000_000
_FEED_HEADER_LIMIT = 262_144
_RSS_1_0_NS = "http://purl.org/rss/1.0/"
_RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_RSS_2_NAMESPACES = {"", "http://backend.userland.com/rss2", _RSS_1_0_NS}
_ATOM_NAMESPACES = {"", "http://www.w3.org/2005/Atom", "http://purl.org/atom/ns#"}
XLINK = "{http://www.w3.org/1999/xlink}href"
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
_SPACE = re.compile(r"\s+")
_EMPHASIS_TAGS = {"bold": "strong", "italic": "em"}
_CITATION_DOI_WITH_PERIOD = re.compile(r"\b10\.\d{4,9}/[^\s<>]+\.$")


class JatsParseError(CrawlerError):
    """The source is not a safely parseable, bounded JATS article."""


def is_article_xml(content: bytes) -> bool:
    """False only when the root element is clearly something other than an article.

    Such a file is shown as sent, never interpreted. Entity declarations, unreadable roots and article
    collections stay with the strict article parser, which refuses them with its own explanation.
    """
    if not content or len(content) > MAX_INPUT_BYTES or b"<!ENTITY" in content.replace(b"\x00", b"").upper():
        return True
    try:
        with io.BytesIO(content) as stream:
            for _, item in DefusedET.iterparse(stream, events=("start",), forbid_dtd=False,
                                               forbid_entities=True, forbid_external=True):
                name = item.tag.rsplit("}", 1)[-1].lower() if isinstance(item.tag, str) else ""
                return "article" in name or name in {"response", "error", "oai-pmh"}
    except (DefusedET.ParseError, DefusedXmlException, ValueError, OSError):
        return True
    return True


def detect_xml_feed_kind(content: bytes) -> str | None:
    """Safely inspect the XML root element to identify RSS/Atom syndication feeds."""
    if not isinstance(content, bytes) or not content or len(content) > MAX_INPUT_BYTES:
        return None
    header = content[:_FEED_HEADER_LIMIT]
    # Cover UTF-16/32 spellings too; never let entity declarations enter feed sniffing.
    if b"<!ENTITY" in header.replace(b"\x00", b"").upper():
        return None
    namespaces: set[str] = set()
    try:
        with io.BytesIO(header) as stream:
            for event, item in DefusedET.iterparse(
                stream,
                events=("start", "start-ns"),
                forbid_dtd=False,
                forbid_entities=True,
                forbid_external=True,
            ):
                if event == "start-ns":
                    namespaces.add(item[1])
                    if len(namespaces) > 128:
                        return None
                elif event == "start":
                    tag = item.tag
                    if not isinstance(tag, str):
                        return None
                    if tag.startswith("{") and "}" in tag:
                        namespace, local = tag[1:].split("}", 1)
                    else:
                        namespace, local = "", tag
                    if local == "rss" and namespace in _RSS_2_NAMESPACES:
                        return "rss"
                    if local == "feed" and namespace in _ATOM_NAMESPACES:
                        return "atom"
                    if namespace == _RDF_NS and local == "RDF" and _RSS_1_0_NS in namespaces:
                        return "rss"
                    return None
    except (DefusedET.ParseError, DefusedXmlException, ValueError, OSError):
        return None
    return None


def _tag(node) -> str:
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def _children(node, name: str):
    return [child for child in node if _tag(child) == name] if node is not None else []


def _child(node, name: str):
    return next(iter(_children(node, name)), None)


def _desc(node, name: str):
    return [child for child in node.iter() if _tag(child) == name] if node is not None else []


def _plain(node) -> str:
    return _SPACE.sub(" ", "".join(node.itertext())).strip() if node is not None else ""


def _text_child(node, name: str) -> str:
    return _plain(_child(node, name))


def _md_text(value: str) -> str:
    """Keep encoded source markup/link syntax as text in the Markdown artifact."""
    return re.sub(r"([\\`*_\[\]])", r"\\\1", escape(value, quote=False))


def _needs_emphasis_tags(node) -> bool:
    """Use inline HTML where adjacent or non-flanking Markdown markers can fail."""
    previous, following = node.getprevious(), node.getnext()
    before = (node.getparent().text if previous is None else previous.tail) or ""
    after = node.tail or ""
    if ((not before and previous is not None and _tag(previous) in _EMPHASIS_TAGS)
            or (not after and following is not None and _tag(following) in _EMPHASIS_TAGS)):
        return True
    text = "".join(node.itertext())
    if not text:
        return False

    def touches_punctuation(outer, inner):
        return outer and not outer.isspace() and category(outer)[0] not in "PS" and category(inner)[0] in "PS"

    return bool(touches_punctuation(before[-1:], text[0])
                or touches_punctuation(after[:1], text[-1]))


def _md_url(value: str) -> str:
    # Parentheses/backslashes delimit Markdown destinations even when HTTP URLs
    # permit them. Keep the structured URL unchanged; quote only its rendering.
    return value.replace("\\", "%5C").replace("(", "%28").replace(")", "%29")


def _body_identity(body) -> str | None:
    """Stable structural source identity, independent of front/back metadata.

    IDs are labels rather than content; math tags/attributes, table spans, links,
    source text, captions and section titles all remain significant.
    """
    if body is None:
        return None
    def normalized(node):
        attrs = sorted((etree.QName(key).localname, value) for key, value in node.attrib.items()
                       if etree.QName(key).localname not in {"id", "rid"})
        return [_tag(node), attrs, _SPACE.sub(" ", node.text or "").strip(),
                [[normalized(child), _SPACE.sub(" ", child.tail or "").strip()]
                 for child in node if _tag(child) != "ref-list"]]
    source = json.dumps(normalized(body), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _primary_body_prose(body) -> tuple[list[str], int, int]:
    """Collect paragraph prose once, in source order, across nested display blocks.

    A paragraph containing a nested quotation can contribute segments both
    before and after that quotation. Its descendant paragraph text belongs to
    the descendant only, avoiding duplicate text and preserving the tail order.
    """
    if body is None:
        return [], 0, 0
    excluded = {"fig", "caption", "table-wrap", "table", "ref-list", "fn"}
    block_boundaries = {"p", "disp-quote", "sec", "list", "list-item", "boxed-text"}
    segments = []
    contributing_paragraphs = set()
    active_paragraph = None
    active_parts = []

    def flush():
        nonlocal active_paragraph, active_parts
        value = _SPACE.sub(" ", "".join(active_parts)).strip()
        if value:
            segments.append(value)
            contributing_paragraphs.add(active_paragraph)
        active_paragraph = None
        active_parts = []

    def emit(text, paragraph):
        nonlocal active_paragraph
        if paragraph is None or not text:
            return
        if paragraph is not active_paragraph:
            flush()
            active_paragraph = paragraph
        active_parts.append(text)

    def visit(node, paragraph=None):
        name = _tag(node)
        if name in excluded:
            flush()
            return
        if name in block_boundaries:
            flush()
        if name == "p":
            paragraph = node
        emit(node.text, paragraph)
        for child in node:
            visit(child, paragraph)
            # A child's tail belongs to its parent paragraph, never to the
            # child paragraph or an excluded figure/table/footnote subtree.
            emit(child.tail, paragraph)
        if name in block_boundaries:
            flush()

    visit(body)
    flush()
    return segments, len(contributing_paragraphs), len(_desc(body, "p"))


def _web_url(value: str, base: str | None = None) -> str | None:
    value = value.strip()
    if not value:
        return None
    if base:
        value = urljoin(base, value)
    try:
        parsed = urlsplit(value)
        clean = normalize_url(value)
        host = parsed.hostname or ""
        if host.lower() == "localhost" or host.lower().endswith(".localhost"):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass  # DNS is checked by SafeFetcher if a caller later fetches it.
        fragment = quote(parsed.fragment, safe="/?:@-._~!$&*+,;=%")
        return clean + ("#" + fragment if fragment else "")
    except (ValueError, TypeError):
        return None


def _canonical_link_identifier(kind: str, value: str) -> tuple[str | None, str | None]:
    """Interpret explicitly typed citation identifiers without resolving API-relative paths."""
    value = value.strip()
    kind = kind.lower()
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None, None
    if kind == "doi":
        if host in {"doi.org", "dx.doi.org", "www.doi.org"}:
            value = unquote(parsed.path).lstrip("/")
        elif value.lower().startswith("doi:"):
            value = value[4:].strip()
        if not re.fullmatch(r"10\.\d{4,9}/[^\s<>]+", value, flags=re.IGNORECASE):
            return None, None
        return value, _web_url("https://doi.org/" + quote(value, safe="/:._-()"))
    if kind == "pmid":
        if host == "pubmed.ncbi.nlm.nih.gov":
            value = parsed.path.strip("/")
        elif value.lower().startswith("pmid:"):
            value = value[5:].strip()
        if not re.fullmatch(r"[1-9]\d*", value):
            return None, None
        return value, f"https://pubmed.ncbi.nlm.nih.gov/{value}/"
    if kind == "pmcid":
        if host in {"pmc.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"}:
            match = re.search(r"/(?:pmc/)?articles/(PMC[1-9]\d*)/?$", parsed.path, re.IGNORECASE)
            value = match[1] if match else value
        elif value.lower().startswith("pmcid:"):
            value = value[6:].strip()
        if not re.fullmatch(r"PMC[1-9]\d*", value, flags=re.IGNORECASE):
            return None, None
        value = value.upper()
        return value, f"https://pmc.ncbi.nlm.nih.gov/articles/{value}/"
    return None, None


def _anchor(identifier: str) -> str:
    return f'<a id="{escape(identifier, quote=True)}"></a>\n\n' if identifier else ""


def _graphic_formula_parts(node) -> list:
    """Find observed image sources only when a formula has no expression text."""
    if (node.text or "").strip():
        return []
    images = []
    for child in node:
        tag = _tag(child)
        if (child.tail or "").strip():
            return []
        if tag in {"label", "caption", "alt-text", "long-desc", "attrib"}:
            continue
        if tag == "alternatives":
            alternatives = _graphic_formula_parts(child)
            if not alternatives:
                return []
            images.extend(alternatives)
        elif tag in {"graphic", "inline-graphic"}:
            if (child.get(XLINK) or child.get("href") or "").strip():
                images.append(child)
        else:
            return []
    return images


def _literal(value: str, language: str) -> str:
    fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", value)), default=3))
    return f"\n\n{fence}{language}\n{value}\n{fence}\n\n"


def _inline_literal(value: str) -> str:
    fence = "`" * max(1, max((len(run) + 1 for run in re.findall(r"`+", value)), default=1))
    padding = " " if value.startswith("`") or value.endswith("`") else ""
    return fence + padding + value + padding + fence


def _safe_tree(content: bytes):
    if not isinstance(content, bytes) or not content:
        raise JatsParseError("JATS input must be a nonempty byte string.", code="unsupported")
    if len(content) > MAX_INPUT_BYTES:
        raise JatsParseError("JATS input exceeds the 10 MiB limit.", code="parser_limit")
    # UTF-16/32 spellings are covered too. Standard external JATS DOCTYPE
    # declarations are accepted but never loaded; custom entities are not.
    if b"<!ENTITY" in content.replace(b"\x00", b"").upper():
        raise JatsParseError("JATS entity declarations are not permitted.", code="unsupported")
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True,
                             dtd_validation=False, attribute_defaults=False,
                             remove_comments=True, remove_pis=True, recover=False,
                             huge_tree=False)
    try:
        root = etree.fromstring(content, parser=parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise JatsParseError("Invalid or excessive-depth JATS XML.", code="unsupported") from exc
    if _tag(root) != "article":
        raise JatsParseError("Expected one JATS article root, not a response or article collection.",
            code="unsupported")
    count = 0
    pending = [(root, 1)]
    while pending:
        node, depth = pending.pop()
        count += 1
        if isinstance(node, etree._Entity):
            raise JatsParseError("JATS entity references are not permitted.", code="unsupported")
        if count > MAX_XML_NODES or depth > MAX_XML_DEPTH:
            raise JatsParseError("JATS XML node/depth limit exceeded.", code="parser_limit")
        pending.extend((child, depth + 1) for child in node)
    return root


def _date_value(node) -> tuple[str | None, str | None]:
    raw = node.get("iso-8601-date", "").strip()
    if raw:
        try:
            if re.fullmatch(r"\d{4}", raw):
                date(int(raw), 1, 1)
                return raw, "year"
            if re.fullmatch(r"\d{4}-\d{2}", raw):
                date(int(raw[:4]), int(raw[5:]), 1)
                return raw, "month"
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                return date.fromisoformat(raw).isoformat(), "day"
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).isoformat(), "datetime"
        except ValueError:
            return None, None
    year = _text_child(node, "year")
    month = _text_child(node, "month")
    day = _text_child(node, "day")
    if not year.isdigit() or len(year) != 4:
        return None, None
    try:
        if not month:
            date(int(year), 1, 1)
            return year, "year"
        if not month.isdigit():
            month = str(next(index for index in range(1, 13)
                             if month.casefold() in {calendar.month_name[index].casefold(),
                                                     calendar.month_abbr[index].casefold()}))
        value = date(int(year), int(month), int(day) if day else 1)
        return (value.isoformat(), "day") if day else (value.strftime("%Y-%m"), "month")
    except (ValueError, StopIteration):
        return None, None


def _publication_dates(meta):
    dates = []
    for node in _children(meta, "pub-date"):
        value, precision = _date_value(node)
        dates.append({"value": value, "precision": precision,
                      "date_type": node.get("date-type") or node.get("pub-type") or "",
                      "format": node.get("publication-format") or node.get("pub-type") or "",
                      "raw": etree.tostring(node, encoding="unicode", with_tail=False),
                      "source": "article/front/article-meta/pub-date"})
    eligible = [item for item in dates if item["value"] and item["date_type"].lower() not in {
        "received", "accepted", "revised", "corrected", "retracted",
    }]
    def priority(item):
        fmt = item["format"].lower()
        return (0 if fmt in {"epub", "epublish", "electronic", "online"} else 1,
                1 if item["date_type"].lower() == "preprint" else 0)
    selected = min(eligible, key=priority) if eligible else None
    provenance = ({"source": selected["source"], "raw": selected["raw"],
                   "precision": selected["precision"], "date_type": selected["date_type"],
                   "format": selected["format"],
                   "selection": "prefer electronic/online publication; otherwise source order"}
                  if selected else None)
    return dates, selected["value"] if selected else None, provenance


def _name(node) -> str:
    person = _child(node, "name")
    if person is None:
        alternatives = _child(node, "name-alternatives")
        person = _child(alternatives, "name")
        if person is None and alternatives is not None:
            return _name(alternatives)
    if person is not None:
        parts = ([_text_child(person, "surname"), _text_child(person, "given-names")]
                 if person.get("name-style") == "eastern" else
                 [_text_child(person, "given-names"), _text_child(person, "surname")])
        return " ".join(filter(None, [_text_child(person, "prefix"), *parts, _text_child(person, "suffix")]))
    for tag in ("string-name", "collab", "collab-name", "anonymous"):
        value = _child(node, tag)
        if value is not None:
            return _plain(value) or ("Anonymous" if tag == "anonymous" else "")
    return ""


def _author_metadata(meta):
    affiliation_map = {node.get("id"): _plain(node) for node in _desc(meta, "aff") if node.get("id")}
    authors = []
    details = []
    for node in _desc(meta, "contrib"):
        if node.get("contrib-type", "author").lower() != "author":
            continue
        name = _name(node)
        if not name:
            continue
        ids = [rid for xref in _desc(node, "xref") if xref.get("ref-type") == "aff"
               for rid in xref.get("rid", "").split()]
        orcid = next((_plain(item) for item in _children(node, "contrib-id")
                      if item.get("contrib-id-type", "").lower() == "orcid"), None)
        inline_affs = [_plain(item) for item in _children(node, "aff")]
        authors.append(name)
        details.append({"name": name, "affiliation_ids": list(dict.fromkeys(ids)),
                        "affiliations": [affiliation_map[rid] for rid in ids if rid in affiliation_map] + inline_affs,
                        "orcid": orcid, "source": "article/front/article-meta/contrib-group/contrib"})
    return authors, details, affiliation_map


def _permissions(meta):
    permissions = _children(meta, "permissions")
    licenses = []
    for permission in permissions:
        for node in _children(permission, "license"):
            url = _web_url(node.get(XLINK) or node.get("href") or "")
            if not url:
                url = next((target for item in node.iter() if _tag(item) == "license_ref"
                            if (target := _web_url(_plain(item)))), None)
            licenses.append({"type": node.get("license-type"), "url": url, "text": _plain(node),
                             "source": "article/front/article-meta/permissions/license"})
        for node in _children(permission, "license_ref"):
            licenses.append({"type": None, "url": _web_url(_plain(node)), "text": _plain(node),
                             "source": "article/front/article-meta/permissions/license_ref"})
    def values(name):
        return list(dict.fromkeys(value for item in permissions for node in _children(item, name)
                                  if (value := _plain(node))))
    return {"licenses": licenses,
            "copyright_statement": "; ".join(values("copyright-statement")) or None,
            "copyright_year": "; ".join(values("copyright-year")) or None,
            "copyright_holder": "; ".join(values("copyright-holder")) or None}


class _Renderer:
    def __init__(self, url: str):
        self.url = url
        self.sections = []
        self.references = []
        self.figures = []
        self._figure_records = {}
        self.tables = []
        self.math = []
        self.resources = []
        self.links = []
        self.source_links = []
        self.source_assets = []
        self._assets_by_node = {}
        self.warnings = []

    def link(self, url: str | None, label: str, kind: str):
        if url and url not in self.links:
            self.links.append(url)
            self.resources.append({"url": url, "label": label, "type": kind, "downloaded": False})

    def external_link(self, node) -> dict:
        raw = node.get(XLINK) or node.get("href") or _plain(node)
        kind = node.get("ext-link-type", "").lower()
        identifier = None
        if kind in {"doi", "pmid", "pmcid"}:
            identifier, target = _canonical_link_identifier(kind, raw)
        else:
            target = _web_url(raw)
            # The transport endpoint is not evidence of the publisher's asset
            # directory. Only an explicit source xml:base supplies that context.
            if (not target and kind != "google-scholar" and node.base
                    and urlsplit(node.base).scheme in {"http", "https"}):
                target = _web_url(raw, node.base)
        record = {"type": kind or "uri", "href": raw, "label": _plain(node),
                  "identifier": identifier, "url": target}
        if record not in self.source_links:
            self.source_links.append(record)
        self.link(target, record["label"] or identifier or raw, "source")
        if raw and target is None:
            self.warnings.append("Some external source links are preserved unresolved; relative links require an explicit HTTP(S) xml:base.")
        return record

    def mixed(self, node) -> str:
        parts = [_md_text(_SPACE.sub(" ", node.text or ""))]
        previous = None

        def citation_identifier(item):
            if item is None or not _plain(item):
                return False
            attribute = {"pub-id": "pub-id-type", "ext-link": "ext-link-type"}.get(_tag(item))
            return bool(attribute and item.get(attribute, "").lower() in {"doi", "pmid", "pmcid"})

        for child in node:
            # Citation exports often concatenate independent identifier fields
            # without a text tail. Delimit just these structural boundaries;
            # the citation's prose and existing punctuation remain untouched.
            if (_tag(node) == "mixed-citation" and citation_identifier(previous)
                    and citation_identifier(child) and not previous.tail):
                parts.append("; ")
            elif _tag(node) == "mixed-citation" and citation_identifier(child):
                preceding_text = node.text if previous is None else previous.tail
                # Some exports append a typed ID directly after a DOI in prose,
                # including when the source places a full stop after the DOI.
                if preceding_text and (preceding_text[-1].isalnum()
                                       or _CITATION_DOI_WITH_PERIOD.search(preceding_text)):
                    parts.append(" ")
            parts.append(self.inline(child))
            parts.append(_md_text(_SPACE.sub(" ", child.tail or "")))
            previous = child
        return "".join(parts)

    def inline(self, node) -> str:
        name = _tag(node)
        if name in {"sub-article", "response"}:
            return ""
        if name in {"inline-formula", "disp-formula", "math", "tex-math"}:
            return self.formula(node, display=name == "disp-formula")
        if name in _EMPHASIS_TAGS:
            text = self.mixed(node)
            if not text.strip():
                return text
            leading, trailing = re.match(r"^\s*", text)[0], re.search(r"\s*$", text)[0]
            if _needs_emphasis_tags(node):
                tag = _EMPHASIS_TAGS[name]
                return leading + f"<{tag}>{text.strip()}</{tag}>" + trailing
            marker = "**" if name == "bold" else "*"
            return leading + marker + text.strip() + marker + trailing
        if name in {"sup", "sub"}:
            return f"<{name}>" + self.mixed(node) + f"</{name}>"
        if name in {"monospace", "code"}:
            return _inline_literal(_plain(node))
        if name in {"break", "br"}:
            return "  \n"
        if name == "xref":
            targets = node.get("rid", "").split()
            label = _plain(node)
            # A bibliography range can carry unlabeled intermediate targets.
            # Keep the links without inserting internal IDs into visible prose.
            if node.get("ref-type") == "bibr" and not label:
                return "".join(f'<a href="#{escape(target, quote=True)}"></a>'
                               for target in targets)
            label = label or ", ".join(targets)
            if not targets:
                return _md_text(label)
            rendered = f'<a href="#{escape(targets[0], quote=True)}">{escape(label)}</a>'
            if len(targets) > 1:
                rendered += " (" + ", ".join(f'<a href="#{escape(t, quote=True)}">{escape(t)}</a>' for t in targets[1:]) + ")"
            return rendered
        if name in {"ext-link", "uri"}:
            record = self.external_link(node)
            target = record["url"]
            label = self.mixed(node).strip()
            # Publisher citation helpers often have no display text. Keep
            # their identifiers and targets in metadata without repeating the
            # citation or expanding opaque search queries into article prose.
            if not label and any(_tag(parent) in {"mixed-citation", "element-citation"}
                                 for parent in node.iterancestors()):
                return ""
            label = label or _md_text(record["identifier"] or (record["href"] if target else ""))
            return f"[{label}]({_md_url(target)})" if target else label
        if name in {"fig", "table-wrap", "sec", "p", "list", "disp-quote", "ref-list", "ref", "statement",
                    "supplementary-material", "media", "graphic", "inline-graphic"}:
            # JATS paragraphs may contain display objects (including interview
            # quotations). Their Markdown markers must begin a separate block,
            # even when the XML has no whitespace before or after the object.
            rendered = self.block(node).strip()
            return "\n\n" + rendered + "\n\n" if rendered else ""
        return self.mixed(node)

    def formula(self, node, *, display=False):
        variants = []
        tex = _desc(node, "tex-math")
        maths = _desc(node, "math")
        for item in tex:
            variants.append({"format": "tex", "source": "".join(item.itertext()).strip()})
        for item in maths:
            variants.append({"format": "mathml", "source": etree.tostring(item, encoding="unicode", with_tail=False)})
        if not variants:
            images = _graphic_formula_parts(node)
            if images:
                return self.formula_images(node, images)
            variants = [{"format": "text", "source": _plain(node)}]
        chosen = variants[0]
        self.math.append({"id": node.get("id", ""), **chosen, "alternatives": variants[1:],
                          "meaning_verified": False})
        if chosen["format"] == "tex":
            value = ("[TeX source — rendering and meaning unverified]" + _literal(chosen["source"], "tex")
                     if display else "[TeX source: " + _inline_literal(chosen["source"]) + "]")
        elif chosen["format"] == "mathml":
            value = "[MathML source — rendering and meaning unverified]" + _literal(chosen["source"], "xml")
        else:
            value = "[Formula text — layout unverified: " + _md_text(chosen["source"]) + "]"
        return _anchor(node.get("id", "")) + value

    def formula_images(self, node, images) -> str:
        identifier = node.get("id", "")
        label = _text_child(node, "label")
        caption = _text_child(node, "caption")
        context = {"id": identifier, "label": label, "caption": caption,
                   "provenance": node.getroottree().getpath(node).lstrip("/"),
                   "meaning_verified": False}
        assets = [self.graphic(image, formula=context) for image in images]
        self.math.append({**context, "format": "image_reference", "source": "", "alternatives": [],
                          "alt": _text_child(node, "alt-text"), "assets": assets})
        label_text = f" (source label: {_md_text(label)})" if label else ""
        refs = ", ".join(_anchor(image["id"]) + _inline_literal(_SPACE.sub(" ", image["href"]))
                         for image in assets)
        caption_text = " " + _md_text(caption) if caption else ""
        return (_anchor(identifier) + f"[Formula image reference{label_text} — not downloaded or interpreted] "
                + refs + caption_text)

    def graphic(self, node, *, formula: dict | None = None) -> dict:
        href = node.get(XLINK) or node.get("href") or ""
        target = _web_url(href)
        if not target and node.base and urlsplit(node.base).scheme in {"http", "https"}:
            target = _web_url(href, node.base)
        if href and not target:
            self.warnings.append("Relative source asset hrefs are preserved unresolved; API URL paths are not assumed to be asset locations.")
        alt = _text_child(node, "alt-text")
        if href:
            record = {"id": node.get("id", ""), "type": _tag(node), "source_href": href,
                      "url": target, "alt": alt, "downloaded": False,
                      "provenance": node.getroottree().getpath(node).lstrip("/")}
            if formula is not None:
                record["formula"] = formula
                record["visual_meaning_verified"] = False
            previous = self._assets_by_node.get(node)
            if previous is None:
                self._assets_by_node[node] = record
                self.source_assets.append(record)
            elif formula is not None:
                # Keep one source entry if a table and a formula visit the same node.
                previous.update(record)
        kind = "image" if _tag(node) in {"graphic", "inline-graphic"} else "supplement"
        self.link(target, alt or href, kind)
        image = {"href": href, "url": target, "alt": alt, "downloaded": False}
        if formula is not None and href:
            image.update(id=record["id"], provenance=record["provenance"], visual_meaning_verified=False)
        elif _tag(node) in {"graphic", "inline-graphic"}:
            # A nested supplement belongs to its nearest figure, not every
            # ancestor figure. Table images keep their separate table context.
            owner = next((parent for parent in node.iterancestors()
                          if _tag(parent) in {"fig", "table-wrap"}), None)
            if owner in self._figure_records:
                self._figure_records[owner]["images"].append(image)
        return image

    def figure(self, node, level):
        caption = _child(node, "caption")
        label = _text_child(node, "label") or "Figure"
        parent = next((item for item in node.iterancestors() if _tag(item) == "fig"), None)
        children = [item for item in _desc(node, "fig") if item is not node
                    and next((ancestor for ancestor in item.iterancestors()
                              if _tag(ancestor) == "fig"), None) is node
                    and not any(_tag(ancestor) in {"sub-article", "response"}
                                for ancestor in item.iterancestors())]
        record = {"id": node.get("id", ""), "label": label, "caption": _plain(caption),
                  "alt": _text_child(node, "alt-text"), "images": [],
                  "long_description": "\n\n".join(_plain(item) for item in _children(node, "long-desc")),
                  "attribution": "\n\n".join(_plain(item) for item in _children(node, "attrib")),
                  "parent_id": parent.get("id") if parent is not None else None,
                  "child_ids": [item.get("id") for item in children if item.get("id")],
                  "specific_use": node.get("specific-use"),
                  "provenance": node.getroottree().getpath(node).lstrip("/"),
                  "visual_meaning_verified": False}
        self.figures.append(record)
        self._figure_records[node] = record
        output = _anchor(node.get("id", "")) + "#" * min(level, 6) + " " + _md_text(label) + "\n\n"
        # eLife places child figures inside paragraph wrappers. Traverse those
        # wrappers once in source order so their captions/anchors are retained,
        # while each image receives its own nearest figure's caption.
        for child in node:
            name = _tag(child)
            if name in {"label", "alt-text"}:
                continue
            if name == "caption":
                output += self.blocks(child, level + 1)
            elif name in {"graphic", "inline-graphic"}:
                image = self.graphic(child)
                output += (f"Image reference: {image['url']}\n\n" if image["url"] else
                           f"Image reference (unresolved): {_md_text(image['href'])}\n\n")
            else:
                output += self.block(child, level + 1)
            if (child.tail or "").strip():
                output += _md_text(_SPACE.sub(" ", child.tail).strip()) + "\n\n"
        return output

    def table(self, node, level):
        label = _text_child(node, "label") or "Table"
        caption = _child(node, "caption")
        tables = _desc(node, "table")
        raw = "\n".join(etree.tostring(item, encoding="unicode", with_tail=False) for item in tables)
        table_nodes = set(tables)
        assets = []
        for item in node.iterdescendants():
            kind = _tag(item)
            if kind == "graphic" or (kind == "inline-graphic"
                                     and any(parent in table_nodes for parent in item.iterancestors())):
                assets.append((kind, self.graphic(item)))
        self.tables.append({"id": node.get("id", ""), "label": label,
                            "caption": _plain(caption), "xml": raw, "images": [image for _, image in assets],
                            "alt": _text_child(node, "alt-text"),
                            "layout_verified": False})
        output = _anchor(node.get("id", "")) + "#" * min(level, 6) + " " + _md_text(label) + "\n\n"
        output += self.blocks(caption, level + 1)
        if raw:
            output += "[Original table XML — row/column structure retained, not visually verified]" + _literal(raw, "xml")
        for kind, image in assets:
            if kind == "graphic":
                output += f"Table image reference: {_md_text(image['url'] or image['href'])}\n\n"
        for foot in _children(node, "table-wrap-foot"):
            output += self.blocks(foot, level + 1)
        return output

    def reference(self, node):
        label = _text_child(node, "label")
        citation = _child(node, "mixed-citation")
        if citation is None:
            citation = _child(node, "element-citation")
        metadata_source = citation
        if citation is None:
            alternatives = _child(node, "citation-alternatives")
            if alternatives is not None:
                # These are alternate representations of one citation, not
                # consecutive prose. Prefer the publisher's display text while
                # retaining identifiers/links supplied by either representation.
                metadata_source = alternatives
                citation = _child(alternatives, "mixed-citation")
                if citation is None:
                    citation = _child(alternatives, "element-citation")
        if citation is None:
            citation = node
        if metadata_source is None:
            metadata_source = citation
        source_links = [self.external_link(item) for item in _desc(metadata_source, "ext-link")]
        ids = {item.get("pub-id-type", "").lower(): _plain(item) for item in _desc(metadata_source, "pub-id")}
        for record in source_links:
            if record["identifier"]:
                ids.setdefault(record["type"], record["identifier"])
        doi, doi_url = _canonical_link_identifier("doi", ids.get("doi", ""))
        pmid, pmid_url = _canonical_link_identifier("pmid", ids.get("pmid", ""))
        pmcid, pmcid_url = _canonical_link_identifier("pmcid", ids.get("pmcid", ""))
        if _tag(citation) == "element-citation":
            pieces = []
            for child in citation:
                if _tag(child) == "person-group":
                    names = [_name(person) if _tag(person) == "contrib" else
                             " ".join(filter(None, (_text_child(person, "given-names"), _text_child(person, "surname"))))
                             for person in child if _tag(person) in {"name", "contrib"}]
                    pieces.append("; ".join(filter(None, names)) or _plain(child))
                else:
                    pieces.append(_plain(child))
            text = _md_text(". ".join(piece for piece in pieces if piece))
        else:
            text = self.mixed(citation).strip()
        target = doi_url
        if not target:
            target = next((item["url"] for item in source_links if item["url"]), None)
        target = target or pmid_url or pmcid_url
        self.references.append({"id": node.get("id", ""), "label": label, "text": text,
                                "doi": doi, "pmid": pmid, "pmcid": pmcid, "source_url": target,
                                "source_links": source_links,
                                "provenance": node.getroottree().getpath(node).lstrip("/")})
        self.link(target, label or text[:120], "reference")
        return _anchor(node.get("id", "")) + (f"[{_md_text(label)}] " if label else "") + text + (f" [Source]({_md_url(target)})" if target else "") + "\n\n"

    def blocks(self, node, level=2):
        if node is None:
            return ""
        output = (_md_text(_SPACE.sub(" ", node.text or "").strip()) + "\n\n") if (node.text or "").strip() else ""
        for child in node:
            output += self.block(child, level)
            if (child.tail or "").strip():
                output += _md_text(_SPACE.sub(" ", child.tail).strip()) + "\n\n"
        return output

    def block(self, node, level=2):
        name = _tag(node)
        if name in {"sub-article", "response"}:
            return ""
        if name == "sec":
            title = _text_child(node, "title") or _text_child(node, "label") or "Section"
            self.sections.append({"id": node.get("id", ""), "title": title, "level": level})
            content = "".join(self.block(child, level + 1) for child in node if _tag(child) not in {"title", "label"})
            return _anchor(node.get("id", "")) + "#" * min(level, 6) + " " + _md_text(title) + "\n\n" + content
        if name == "title":
            return "#" * min(level, 6) + " " + self.mixed(node).strip() + "\n\n"
        if name == "p":
            text = self.mixed(node).strip()
            # A paragraph's literal plus sign is not a JATS list marker.
            if text == "+" or text.startswith("+ "):
                text = "\\" + text
            return text + "\n\n"
        if name == "statement":
            label = node.get("content-type", "")
            if (not re.fullmatch(r"H[0-9]+", label)
                    or _text_child(node, "label") or _text_child(node, "title")):
                label = ""
            return _anchor(node.get("id", "")) + (label + "\n\n" if label else "") + self.blocks(node, level)
        if name == "fig":
            return self.figure(node, level)
        if name == "table-wrap":
            return self.table(node, level)
        if name in {"disp-formula", "inline-formula", "math", "tex-math"}:
            return self.formula(node, display=True) + "\n\n"
        if name == "ref-list":
            heading = _text_child(node, "title") or "References"
            output = _anchor(node.get("id", "")) + "#" * min(level, 6) + " " + _md_text(heading) + "\n\n"
            for child in node:
                if _tag(child) not in {"title", "label"}:
                    # Bibliographies can group references in nested ref-lists.
                    # Visit direct children in order so surrounding references,
                    # subgroup headings and explanatory notes keep their place.
                    output += self.block(child, level + 1)
                if (child.tail or "").strip():
                    output += _md_text(_SPACE.sub(" ", child.tail).strip()) + "\n\n"
            return output
        if name == "ref":
            return self.reference(node)
        if name == "list":
            output = ""
            for index, item in enumerate(_children(node, "list-item"), 1):
                marker = f"{index}. " if node.get("list-type") in {"order", "ordered"} else "- "
                text = self.blocks(item, level).strip()
                # CommonMark uses the complete marker width for item continuation.
                output += marker + text.replace("\n", "\n" + " " * len(marker)) + "\n"
            return output + "\n"
        if name in {"disp-quote", "verse-group"}:
            text = self.blocks(node, level).strip()
            return "\n".join("> " + line if line else ">" for line in text.splitlines()) + "\n\n"
        if name == "verse-line":
            return self.mixed(node).strip() + "  \n"
        if name in {"code", "preformat"}:
            return _literal("".join(node.itertext()), node.get("language", ""))
        if name in {"fn", "app"}:
            return _anchor(node.get("id", "")) + self.blocks(node, level)
        if name in {"body", "back", "caption", "ack", "app-group", "fn-group", "floats-group", "boxed-text", "glossary", "def-list", "def-item", "def"}:
            return self.blocks(node, level)
        if name in {"supplementary-material", "media", "graphic", "inline-graphic"}:
            image = self.graphic(node)
            output = _anchor(node.get("id", "")) + self.mixed(node).strip()
            if image["href"]:
                output += f"\n\nSource asset: {_md_text(image['url'] or image['href'])}"
            return output + "\n\n"
        return self.mixed(node).strip() + "\n\n"


def extract_jats(content: bytes, url: str) -> dict:
    """Extract one JATS article, explicitly separating full body from abstract-only records."""
    root = _safe_tree(content)
    front = _child(root, "front")
    meta = _child(front, "article-meta")
    journal = _child(front, "journal-meta")
    publisher_names = list(dict.fromkeys(
        _plain(name)
        for publisher in _children(journal, "publisher")
        for name in _children(publisher, "publisher-name")
        if _plain(name)
    ))
    title = _text_child(_child(meta, "title-group"), "article-title") or url
    ids = [{"type": item.get("pub-id-type", "unknown").lower(), "value": _plain(item)}
           for item in _children(meta, "article-id") if _plain(item)]
    identifiers = {}
    for item in ids:
        identifiers.setdefault(item["type"], item["value"])
    authors, author_details, affiliations = _author_metadata(meta)
    dates, published_at, date_provenance = _publication_dates(meta)
    renderer = _Renderer(url)
    abstracts = _children(meta, "abstract")
    abstract = "\n\n".join(renderer.blocks(item, 3).strip() for item in abstracts)
    body = _child(root, "body")
    prose_segments, paragraph_count, source_paragraph_count = _primary_body_prose(body)
    body_text = "\n\n".join(prose_segments)
    full_text = bool(body is not None and body_text.strip())
    scope = "full_text" if full_text else ("body_without_prose" if body is not None else
                                          "abstract_only" if abstract.strip() else "metadata_only")
    markdown = "# " + _md_text(title) + "\n\n"
    if abstract:
        markdown += "## Abstract\n\n" + abstract + "\n\n"
    if body is not None:
        markdown += "## Body\n\n" + renderer.blocks(body, 3)
    markdown += renderer.blocks(_child(root, "back"), 2)
    markdown += renderer.blocks(_child(root, "floats-group"), 2)
    markdown = markdown.strip()
    if len(markdown) > MAX_OUTPUT_CHARS:
        raise JatsParseError(
            "JATS extracted output exceeds the 2,000,000-character limit; no partial article returned.", code="parser_limit")
    warnings = renderer.warnings
    if not full_text:
        warnings.append("No primary full-text body prose was found; this record must not be counted as a collected full-text article.")
    if renderer.math:
        warnings.append("Formula source is preserved; mathematical meaning and visual rendering have not been verified.")
    if renderer.tables:
        warnings.append("Tables are preserved as source XML; merged cells and visual layout require review.")
    if renderer.figures:
        warnings.append("Figure captions and asset references are preserved; images were not downloaded or interpreted.")
    if _children(root, "sub-article") or _children(root, "response"):
        warnings.append("Nested sub-articles/responses are separate works and are not merged into this article body.")
    if meta is None:
        warnings.append("Article front matter is missing; bibliographic fields remain unknown.")
    images = [{"src": image["url"], "source_href": image["href"],
               "alt": image["alt"] or figure["alt"], "caption": figure["caption"],
               "figure_id": figure["id"], "parent_figure_id": figure["parent_id"],
               "visual_meaning_verified": False, "downloaded": False}
              for figure in renderer.figures for image in figure["images"]]
    images.extend({"src": image["url"], "source_href": image["href"],
                   "alt": image["alt"], "caption": table["caption"],
                   "visual_meaning_verified": False, "downloaded": False}
                  for table in renderer.tables for image in table["images"])
    return {
        "title": title, "title_provenance": "article/front/article-meta/title-group/article-title" if title != url else None,
        "authors": authors, "author_details": author_details, "affiliations": affiliations,
        "author_provenance": "article/front/article-meta/contrib-group/contrib",
        "published_at": published_at, "date_provenance": date_provenance, "publication_dates": dates,
        "identifiers": identifiers, "article_ids": ids,
        "journal": _text_child(_child(journal, "journal-title-group"), "journal-title") or _text_child(journal, "journal-title") or None,
        "publisher": "; ".join(publisher_names) or None,
        "publisher_provenance": "article/front/journal-meta/publisher/publisher-name" if publisher_names else None,
        "volume": _text_child(meta, "volume") or None, "issue": _text_child(meta, "issue") or None,
        "permissions": _permissions(meta), "abstract": abstract,
        "engine": "jats", "markdown": markdown, "full_text": full_text,
        "content_scope": scope, "body_present": body is not None,
        "body_text_chars": len(body_text), "body_paragraph_count": paragraph_count,
        "body_source_paragraph_count": source_paragraph_count,
        "body_prose_segment_count": len(prose_segments),
        "body_text_provenance": "source-order paragraph text counted once; normalized segments separated by two newlines; excludes figure/table/caption/reference/footnote subtrees",
        "body_paragraph_count_provenance": "distinct source p elements contributing their own nonempty primary prose; nested paragraph text belongs only to the nested p",
        "body_hash": _body_identity(body),
        "body_hash_provenance": "normalized primary body XML content/structure, math, tables and captions; excludes front/abstract and back/references; ignores IDs",
        "body_prose_hash": hashlib.sha256(body_text.encode("utf-8")).hexdigest() if body_text else None,
        "sections": renderer.sections[:1000], "section_count": len(renderer.sections), "sections_truncated": len(renderer.sections) > 1000,
        "references": renderer.references[:1000], "reference_count": len(renderer.references),
        "references_truncated": len(renderer.references) > 1000,
        "tables": renderer.tables[:100], "table_count": len(renderer.tables), "tables_truncated": len(renderer.tables) > 100,
        "figures": renderer.figures[:100], "figure_count": len(renderer.figures), "figures_truncated": len(renderer.figures) > 100,
        "math": renderer.math[:200], "math_count": len(renderer.math), "math_truncated": len(renderer.math) > 200,
        "images": images[:100], "image_count": len(images), "images_truncated": len(images) > 100,
        "resources": renderer.resources[:200], "resource_count": len(renderer.resources),
        "resources_truncated": len(renderer.resources) > 200, "links": renderer.links[:1000],
        "source_links": renderer.source_links[:1000], "source_link_count": len(renderer.source_links),
        "source_links_truncated": len(renderer.source_links) > 1000,
        "source_assets": renderer.source_assets[:1000], "source_asset_count": len(renderer.source_assets),
        "source_assets_truncated": len(renderer.source_assets) > 1000,
        "source_provenance": {"format": "JATS XML", "url": url, "article_type": root.get("article-type"),
                              "dtd_version": root.get("dtd-version"), "external_dtd_loaded": False},
        "quality": {"method": "heuristic", "status": "needs_review" if not full_text or renderer.math or renderer.figures or renderer.tables else "extracted",
                    "source_reviewed": False, "model_reviewed": False,
                    "full_text_body_present": full_text, "math_layout_verified": False,
                    "visual_content_verified": False, "bibliographic_source": "explicit JATS front matter"},
        "warnings": list(dict.fromkeys(warnings)),
    }
