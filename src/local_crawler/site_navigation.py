"""Expose literal public navigation targets without evaluating page scripts."""
import re
from urllib.parse import parse_qsl, urljoin, urlsplit

from .network import normalize_url, url_in_scope
from .page_source import ParsedPage, own_tree


_REFRESH = '//meta[translate(@http-equiv,"REFSH","refsh")="refresh"]'


def _navigation_restricted(node):
    """Public navigation may include a nav or header, never a restricted subtree."""
    if node.tag == "a" and len(node.attrib) == 1 and "href" in node.attrib:
        return False
    from .html_visibility import _BODY_PROMOTIONS, _body_restricted, _recovery_restricted

    if node.tag in {"script", "style", "textarea"}:
        return True
    if node.tag == "form" and (
        node.xpath('.//input[translate(@type,"PASSWORD","password")="password"]')
        or re.search(r"(?<![a-z])(?:log[-_]?in|sign[-_]?in)(?:form|box|area|wrap|panel)?(?:$|[^a-z])|로그인",
                     " ".join(node.get(k, "") for k in ("role", "id", "name", "class", "action")), re.I)
    ):
        return True
    if _body_restricted(node, authored=True):
        return True
    if not node.attrib:
        return False
    # Native details are public even when closed. Script-controlled panels
    # and hidden navigation affordances are not automatic read instructions.
    return (node.get("aria-hidden", "").strip().lower() == "true"
            or (node.tag != "details" and _recovery_restricted(node))
            or "data-spoiler" in node.attrib
            or bool(_BODY_PROMOTIONS.intersection(node.get("class", "").lower().split())))


class NavigationScope:
    """Check the original ancestry without changing the body or its image locators."""

    def __init__(self):
        self._allowed = {}

    def allows(self, node):
        if node not in self._allowed:
            parent = node.getparent()
            self._allowed[node] = (parent is None or self.allows(parent)) and not _navigation_restricted(node)
        return self._allowed[node]

    def label(self, node):
        # A public link may contain a hidden filename, or its table row may
        # contain a restricted sibling. Do not join words across a missing part.
        def fragments(part):
            yield part.text or ""
            for child in part:
                if self.allows(child):
                    yield from fragments(child)
                else:
                    yield " "
                yield child.tail or ""

        return " ".join("".join(fragments(node)).split()) if self.allows(node) else ""

    def prune_label(self, node):
        """Keep public label formatting without rendering excluded words as plain text."""
        if not self.allows(node):
            if node.getparent() is not None:
                node.tail = " " + (node.tail or "")
                node.drop_tree()
            return False
        for child in list(node):
            self.prune_label(child)
        return True


def prune_navigation(tree):
    """Prune a dedicated navigation tree, after checking CSS on the original DOM."""
    # Include bare data attributes, login forms and nested articles without
    # keeping a separate, incomplete list of the body filter's attribute names.
    for node in tree.xpath("//*[@*]|//article|//form|//template|//noscript|//script|//style|//textarea"):
        if _navigation_restricted(node):
            if node is tree:
                return None
            if node.getparent() is not None:
                node.tail = " " + (node.tail or "")
                node.drop_tree()
    return tree


def navigation_tree(raw: bytes, base: str, *, content_type: str = "", page: ParsedPage | None = None):
    """Keep the raw tree intact for locators. Prune this navigation copy only."""
    from .html_dom import ExtractionError
    from .html_visibility import _check_interstitial, _prune_static_html

    tree = own_tree(page, raw, base, content_type)
    if tree is None:
        return None
    try:
        # Refresh and seed discovery can run before the article reader.
        _check_interstitial(tree, base)
        _prune_static_html(tree)
    except ExtractionError:
        return None
    return prune_navigation(tree)


def navigation_links(raw: bytes, base: str, *, content_type: str = "", page: ParsedPage | None = None) -> list[dict]:
    page = page or ParsedPage(raw, base, content_type)
    # Pruning only removes nodes: a page without any hop needs no pruned copy.
    if page.root is None or not (page.root.xpath(_REFRESH) or page.root.xpath("//frame[@src]")):
        return []
    return navigation_from_tree(navigation_tree(raw, base, page=page), base)


def navigation_from_tree(tree, base: str) -> list[dict]:
    if tree is None:
        return []
    links = []
    for node in tree.xpath(_REFRESH)[:5]:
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


def immediate_refresh(raw: bytes, base: str, *, content_type: str = "", page: ParsedPage | None = None) -> str | None:
    """Only a unique same-origin immediate refresh is an automatic read hop."""
    candidates = [row["url"] for row in navigation_links(raw, base, content_type=content_type, page=page)
                  if row["source"] == "meta_refresh"]
    origin = base.split("/", 3)[:3]
    return candidates[0] if len(candidates) == 1 and url_in_scope(candidates[0], "/".join(origin) + "/") else None


def embedded_documents(raw: bytes, base: str, *, content_type: str = "",
                       page: ParsedPage | None = None) -> list[dict]:
    """Literal PDF embeds/PDF.js file values only; no script evaluation or fetch."""
    return embedded_from_tree(navigation_tree(raw, base, content_type=content_type, page=page), base)


def embedded_from_tree(tree, base: str) -> list[dict]:
    if tree is None:
        return []
    scope = NavigationScope()
    result = []
    for node in tree.xpath('//iframe[@src]|//embed[@src]|//object[@data]')[:100]:
        # The extractor's own tree still has inline restrictions for body checks.
        if not scope.allows(node):
            continue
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
