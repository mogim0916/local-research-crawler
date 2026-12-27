"""The page formats of the Firecrawl-compatible API: one tree, the main reader's judgement and its Markdown writer.

What to show is chosen on one copy of the page's tree. The main text is chosen by the main reader itself; its pictures
travel beside the text as marks that nothing which weighs text can see.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Sequence
from dataclasses import dataclass

from lxml import etree, html as lxml_html

from .extraction import extract_html_page
from .html_body import _prune_generic_body
from .html_dom import ExtractionError, _drop, _text
from .html_render import RenderOptions, _separate_adjacent_links, _unwrap_layout_tables, mark_picture, mark_source_tables, render_markdown
from .html_styles import _MAX_STEPS, _Index, _Matcher, _selector, _split, hidden_elements
from .html_visibility import _body_restricted, _check_interstitial, _prune_static_html, _public_disclosures
from .network import normalize_url
from .page_source import ParsedPage
from .render_flatten import _SOURCE_ATTRIBUTE
from .urls import absolute_url

MAX_PICTURES = 1000
MAX_LINK_TEXTS = 2000
MAX_ALT_CHARS = 1000

_LAZY_SOURCES = ("data-src", "data-original", "data-lazy-src", "data-original-src")
_CANDIDATE = re.compile(r"[\s,]*(\S*[^\s,])(?:\s+([\d.]{1,12})[wxh])*\s*(?:,|$)")
_LENGTH = re.compile(r"\s*(\d{1,5})(?:\.\d*)?\s*(?:px)?\s*$", re.I)
# The last group are words of real pictures too (google-pixel-9.jpg): they count only as the whole name of a file.
_ORNAMENT = re.compile(r"(?<![a-z])(?:icons?|ico|spacer|trackingpixel|1x1|sprite|emoji)(?![a-z])"
                       r"| (?:blank|pixel|transparent|bullet)[\W\d_]*(?:\.[a-z]+)?$", re.I)
_ICON_SIZE = 32
_CONTROLS = ("script", "style", "noscript", "template", "input", "select", "textarea", "iframe", "frame", "object", "embed",
             "link", "meta", "base")
# Parts that Markdown can only write inside their own kind of box.
_BOXES = {"li": "ul", "tr": "table", "thead": "table", "tbody": "table", "tfoot": "table", "caption": "table"}


@dataclass(frozen=True)
class PageOptions:
    """What a caller may choose. The defaults give the main text with its pictures."""
    only_main: bool = True
    include: tuple[str, ...] = ()        # CSS selectors; what they name is written, main text or not
    exclude: tuple[str, ...] = ()
    frames: bool = True
    pictures: bool = True
    embedded_pictures: bool = False      # write data: addresses too

    @property
    def narrows(self) -> bool:
        """Whether the answer can hold other text than the main reader's Markdown."""
        return not self.only_main or bool(self.include or self.exclude) or not self.frames


def parse_selector(text: str) -> list[list]:
    """A comma list of tags, .classes, #ids, [attributes] and the pseudo-classes of `html_styles._pseudo_test`,
    joined by a space, >, + or ~. ValueError for more."""
    found = [_selector(part, pseudo=True) for part in _split(text)]
    if None in found:
        raise ValueError("태그, .클래스, #아이디, [속성], :not(), :is(), :empty, :first-child, :nth-child() 계열과 "
                         "그 조합(공백, >, +, ~, 쉼표)만 읽을 수 있습니다.")
    return found


class _Finder:
    """Many selectors on one tree, with one bound on the work of all of them. ValueError beyond it."""

    def __init__(self, root):
        self.index, self.budget = _Index.of(root.iter("*")), [_MAX_STEPS]

    def find(self, selector: str) -> list:
        """The elements a selector names, in page order."""
        rules, found = parse_selector(selector), []
        for steps in rules:
            matcher = _Matcher(steps, self.budget)
            found += [node for node in self.index.candidates(steps[-1]) if matcher.fits(node)]
        if len(rules) == 1:
            return found
        known = set(found)
        return [node for node in self.index.everything if node in known]


# ---- Pictures ----

def _largest(srcset: str) -> str:
    """The candidate for the largest screen; the first of equals."""
    best, size = "", -1.0
    for address, number in _CANDIDATE.findall(srcset[:65_536]):
        try:
            found = float(number or 0)
        except ValueError:
            continue
        if found > size:
            best, size = address, found
    return best


def _sources(image):
    """Addresses of one picture, the best one first: `src` is often only what stands there until the picture loads."""
    yield _largest(image.get("data-srcset") or image.get("srcset") or "")
    for name in _LAZY_SOURCES:
        yield image.get(name, "")
    yield image.get("src", "")
    for box in image.iterancestors("picture"):
        for source in box.iter("source"):
            yield _largest(source.get("srcset") or source.get("data-srcset") or "")
    following = image.getnext()
    if following is not None and following.tag == "noscript" and not (image.tail or "").strip():
        for twin in following.iter("img"):
            yield twin.get("src", "")


def _picture_address(image, base: str, embedded: bool) -> str | None:
    waiting = None
    for source in _sources(image):
        source = source.strip()
        if source[:5].lower() == "data:":
            if embedded and source[:11].lower() == "data:image/":
                waiting = waiting or re.sub(r"\s+", "", source)
        elif source and (address := absolute_url(source, base)):
            return address
    return waiting


def _ornament(image, address: str) -> bool:
    """An icon, a spacer or a tracking pixel, by its declared size or its own name."""
    style = dict(part.split(":", 1) for part in image.get("style", "").lower().split(";") if ":" in part)
    style = {name.strip(): value for name, value in style.items()}
    sizes = [int(match[1]) for name in ("width", "height")
             if (match := _LENGTH.match(image.get(name) or style.get(name, "")))]
    if sizes and (min(sizes) <= 2 or max(sizes) <= _ICON_SIZE):
        return True
    name = "" if address[:5] == "data:" else address.partition("?")[0].rpartition("/")[2]
    return _ORNAMENT.search(f"{image.get('class', '')} {name}") is not None


def _mark_pictures(root, base: str, options: PageOptions) -> None:
    written, hidden = 0, hidden_elements(root) if options.pictures and next(root.iter("style"), None) is not None else ()
    for image in list(root.iter("img")):
        address = _picture_address(image, base, options.embedded_pictures) if options.pictures else None
        if address and (written >= MAX_PICTURES or _ornament(image, address) or image in hidden
                        or _body_restricted(image, authored=True)):
            address = None
        written += address is not None
        mark_picture(image, address, " ".join(image.get("alt", "").split())[:MAX_ALT_CHARS] if options.pictures else "")


# ---- What is shown ----

def _with_tree(page: ParsedPage, tree) -> ParsedPage:
    """The same page with an edited tree."""
    edited = copy.copy(page)
    edited.__dict__["_tree"] = tree
    return edited


def _visible_body(root, url: str, base: str):
    """All that a visitor sees, menus and footer included, by the main reader's rules. Changes `root`."""
    _check_interstitial(root, url)
    mark_source_tables(root)
    _prune_static_html(root, preserve_gaps=True)
    body = root.find("body")
    body = root if body is None else body
    if any(_body_restricted(node, authored=False) for node in (body, *body.iterancestors())):
        body.clear()
        return body
    _prune_generic_body(body, authored=False, disclosures=_public_disclosures(body, body, authored=False))
    for node in list(root.iter(*_CONTROLS)):
        if not (node.tag == "script" and node.get("type", "").lower().startswith("math/tex")):
            _drop(node)
    for node in list(body.iter("form", "label")):
        node.drop_tag()
    for node in body.iter("button"):    # a label that a visitor reads, set apart from its neighbours
        node.tag, node.text, node.tail = "span", " " + (node.text or ""), " " + (node.tail or "")
    for node in body.iter("a", "img"):
        name = "href" if node.tag == "a" else "src"
        if (value := node.get(name)) is None or node.tag == "a" and value.strip() == "":
            continue
        if address := absolute_url(value, base, keep_fragment=True):
            node.set(name, address)
        else:
            del node.attrib[name]
    return body


def _only(root, included: set):
    """The chosen elements that are still there, in page order, each once. List items and rows keep a box around them."""
    chosen = [node for node in root.iter("*")
              if node in included and not any(parent in included for parent in node.iterancestors())]
    content, last = lxml_html.Element("div"), None
    for node in chosen:
        parent, box = node.getparent(), _BOXES.get(node.tag)
        node.tail = None
        if node.tag in {"html", "body"}:
            node.tag = "div"
        if box is None:
            content.append(node)
        elif parent is not None and parent is last:
            content[-1].append(node)
        else:
            around = lxml_html.Element("ol" if box == "ul" and parent is not None and parent.tag == "ol" else box)
            around.append(node)
            content.append(around)
        last = parent if box else None
    return content


def _markup(content) -> str:
    content = copy.deepcopy(content)
    etree.strip_elements(content, etree.ProcessingInstruction, with_tail=False)
    for node in content.iter("*"):
        for name in list(node.attrib):
            if name.lower().startswith(("on", "data-local-crawler-")) or name.lower() == "style":
                del node.attrib[name]
    content.tag, content.tail = "body", None
    return lxml_html.tostring(content, encoding="unicode")


def _written(content, url: str) -> str:
    _unwrap_layout_tables(content)
    _separate_adjacent_links(content)
    return render_markdown(content, RenderOptions(document_url=normalize_url(url))).markdown


def write_page(page: ParsedPage, options: PageOptions, *, markup: bool = False, details: dict | None = None) -> dict:
    """{"markdown", "html" if `markup`, "warnings"} of one page. ExtractionError for a page that is no page,
    ValueError for selectors that take too long."""
    tree = page.copy()
    if tree is None:
        raise ExtractionError("HTML could not be parsed.", code="empty")
    base, warnings, finder = page.base_url, [], _Finder(tree) if options.include or options.exclude else None
    included = {node for selector in options.include for node in finder.find(selector)}
    excluded = [node for selector in options.exclude for node in finder.find(selector)]
    if not options.frames:
        excluded += [node for node in tree.iter("*") if _SOURCE_ATTRIBUTE in node.attrib or node.tag in {"iframe", "frame"}]
    for node in excluded:
        if node.tag in {"html", "body"}:
            node.clear()
        else:
            _drop(node)
    _mark_pictures(tree, base, options)

    main, result = None, {}
    if options.only_main and not options.include:
        try:
            article = extract_html_page(page.raw, page.url, page=_with_tree(page, tree))
            main = article["markdown"]
            if details is not None:
                details.update(article)
        except ExtractionError as exc:
            if exc.code != "empty":
                raise
            warnings.append("본문 추출기가 결과를 만들지 못해 보이는 화면 전체를 Markdown으로 변환했습니다.")
    if main is None or markup:
        content = _visible_body(tree, page.url, base)
        if options.include:
            content = _only(tree, included)
        if markup:
            result["html"] = _markup(content)
        if main is None:
            main = _written(content, page.url)
    return {"markdown": main, "warnings": warnings, **result}


def read_attributes(page: ParsedPage, wanted: Sequence[tuple[str, str]]) -> list[dict]:
    """The values of one attribute on all elements that a selector names."""
    finder = _Finder(page.root) if page.root is not None else None
    return [{"selector": selector, "attribute": attribute, "values": [
        " ".join(value.split()) if attribute.lower() == "class" else value
        for node in (finder.find(selector) if finder else ()) if (value := node.get(attribute.lower())) is not None
    ]} for selector, attribute in wanted]


def link_texts(page: ParsedPage) -> list[dict]:
    """Every link of the page with the label that a visitor sees."""
    tree = page.copy()
    if tree is None:
        return []
    base = page.base_url
    targets = [absolute_url(node.get("href"), base, keep_fragment=True) for node in tree.iter("a") if node.get("href", "").strip()]
    body, labels = _visible_body(tree, page.url, base), {}
    for node in body.iter("a"):
        if label := _text(node):
            labels.setdefault(node.get("href"), label)
    return [{"url": url, "text": labels.get(url, "")} for url in list(dict.fromkeys(filter(None, targets)))[:MAX_LINK_TEXTS]]
