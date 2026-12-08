"""Expose literal public navigation targets without evaluating page scripts."""
import re
from urllib.parse import parse_qsl, urljoin, urlsplit

from lxml import html

from .network import normalize_url, url_in_scope


def navigation_links(raw: bytes, base: str) -> list[dict]:
    try:
        tree = html.fromstring(raw)
    except (ValueError, TypeError):
        return []
    links = []
    for node in tree.xpath('//meta[translate(@http-equiv,"REFSH","refsh")="refresh"]')[:5]:
        match = re.fullmatch(r"\s*([01](?:\.0+)?)\s*;\s*url\s*=\s*(.+?)\s*", node.get("content", ""), re.I)
        if match:
            target = match.group(2).strip("\"'")
            links.append((target, "meta_refresh"))
    for node in tree.xpath('//frame[@src]')[:10]:
        links.append((node.get("src"), "frame"))
    found = []
    for raw_url, kind in links:
        try:
            target = normalize_url(urljoin(base, raw_url))
        except ValueError:
            continue
        if target != normalize_url(base) and not any(item["url"] == target for item in found):
            found.append({"url": target, "source": kind})
    return found


def immediate_refresh(raw: bytes, base: str) -> str | None:
    """Only a unique same-origin immediate refresh is an automatic read hop."""
    candidates = [row["url"] for row in navigation_links(raw, base) if row["source"] == "meta_refresh"]
    origin = base.split("/", 3)[:3]
    return candidates[0] if len(candidates) == 1 and url_in_scope(candidates[0], "/".join(origin) + "/") else None


def embedded_documents(raw: bytes, base: str) -> list[dict]:
    """Literal PDF embeds/PDF.js file values only; no script evaluation or fetch."""
    try:
        tree = html.fromstring(raw)
    except (ValueError, TypeError):
        return []
    result = []
    for node in tree.xpath('//iframe[@src]|//embed[@src]|//object[@data]')[:100]:
        try:
            viewer = normalize_url(urljoin(base, node.get("src") or node.get("data")))
            parts = urlsplit(viewer)
            target, basis = viewer, "pdf_embed"
            if parts.path.lower().endswith("/viewer.html") and re.search(r"/pdf(?:\.?js)/", parts.path, re.I):
                values = [value for key, value in parse_qsl(parts.query, max_num_fields=100) if key == "file"]
                if len(values) != 1:
                    continue
                target, basis = normalize_url(urljoin(viewer, values[0])), "pdfjs_literal_file"
            if not urlsplit(target).path.lower().endswith(".pdf"):
                continue
            if not any(row["url"] == target for row in result):
                result.append({"url": target, "source": basis, "viewer_url": viewer})
        except (ValueError, TypeError):
            continue
    return result
