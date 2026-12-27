"""Short statements made by a page, and the fields they answer without a language model."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from html import unescape
from typing import TYPE_CHECKING

from lxml import etree

from .html_dom import _SPACE
from .html_facts import meta_entries
from .html_styles import hidden_elements
from .html_visibility import _body_restricted, _disclosure_restricted, restricted_metadata

if TYPE_CHECKING:
    from .page_source import ParsedPage

MAX_FACTS = 200
MAX_VALUE = 300
_MAX_DEPTH = 16
_MAX_NODES = 20_000
_MAX_SCRIPT = 256_000
_FURNITURE = {"website", "searchaction", "breadcrumblist"}
_PROSE = {"articlebody", "text", "reviewbody", "transcript"}
_DATES = {"date", "datepublished", "publicationdate", "publisheddate", "publishedtime", "datemodified",
          "modifiedtime", "datecreated", "onlinedate"}
_PUBLIC = _DATES | {"headline", "title", "name", "author", "publisher"}
_FIELD = re.compile(r"[\w~-]{1,100}")
_META = re.compile(r"(og:|article:|product:|citation_)(.+)")
_FREE = "isaccessibleforfree"
_LANGUAGE = re.compile(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8}){0,3}")


@dataclass(frozen=True)
class Fact:
    name: str
    value: str
    where: str


def _key(name: str) -> str:
    return name.casefold().replace("_", "").replace("-", "")


def _term(name: str) -> str:
    """Schema.org names can be bare, prefixed or full IRIs."""
    return name.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1].rsplit(":", 1)[-1]


def _type_name(types) -> str:
    if isinstance(types, str):
        types = [types]
    if isinstance(types, list):
        for value in types:
            if isinstance(value, str) and _FIELD.fullmatch(name := _term(value)):
                return name
    return "Thing"


class _Facts:
    """Apply page-wide access declarations even when they follow the data they restrict."""

    def __init__(self):
        self.limited = False
        self.remaining = _MAX_NODES
        # Bound the unrestricted and attribution-only projections independently. A flood of
        # descriptions must not crowd out a byline if a subsequent script marks the page paid.
        self.all: tuple[list[Fact], list[Fact]] = ([], [])
        self.public: tuple[list, list] = ([], [])

    def add(self, path: tuple[str, ...], value: str, where: str, furniture=False, *, origin=None):
        if not value or len(value) > MAX_VALUE or len(path) > _MAX_DEPTH:
            return
        keys = [_key(part) for part in path]
        if _PROSE.intersection(keys) or _FREE in keys or not all(_FIELD.fullmatch(part) for part in path):
            return
        rank = int(furniture or bool(_FURNITURE.intersection(keys)))
        name = ".".join(path)
        # Keep punctuation, number spelling and spacing inside a literal intact.
        value = (_SPACE.sub(" ", value) if where == "microdata" else " ".join(value.splitlines())).strip()
        if not value or len(name) > MAX_VALUE or re.search(r"[\x00\ud800-\udfff]", value):
            return
        fact = Fact(name, value, where)
        if len(self.all[rank]) < MAX_FACTS:
            self.all[rank].append(fact)
        leaf = next((key for key in reversed(keys[1:]) if not key.isdecimal()), "")
        if leaf in _PUBLIC and len(self.public[rank]) < MAX_FACTS:
            self.public[rank].append((fact, origin))

    def result(self, root) -> tuple[Fact, ...]:
        if not self.limited:
            return tuple((self.all[0] + self.all[1])[:MAX_FACTS])
        # On a restricted page even attribution must come from outside a concealed region.
        hidden = hidden_elements(root)
        return tuple(fact for fact, origin in self.public[0] + self.public[1]
                     if origin is None or not any(_hidden(p, hidden) for p in origin.iterancestors()
                                                  if p.tag != "head"))[:MAX_FACTS]

    def visit(self, item, origin, path=(), *, entities=False, furniture=False, escaped=False):
        if self.remaining <= 0 or len(path) > _MAX_DEPTH:
            return
        self.remaining -= 1
        if isinstance(item, dict):
            kind = _type_name(item.get("@type"))
            furniture = furniture or _key(kind) in _FURNITURE
            if not path and "@graph" in item:
                self.visit(item["@graph"], origin, entities=True, furniture=furniture, escaped=escaped)
            if path and "@value" in item:
                self.visit(item["@value"], origin, path, furniture=furniture, escaped=escaped)
            for field, child in item.items():
                if self.remaining <= 0:
                    break
                if not field.startswith("@") and _FIELD.fullmatch(key := _term(field)) and _key(key) not in _PROSE:
                    self.visit(child, origin, (*(path or (kind,)), key), furniture=furniture, escaped=escaped)
        elif isinstance(item, list):
            for index, child in enumerate(item):
                if self.remaining <= 0:
                    break
                self.visit(child, origin, () if entities else (*path, str(index)), furniture=furniture, escaped=escaped)
        elif item is not None and len(path) >= 2:
            value = str(item).lower() if isinstance(item, bool) else item
            self.add(path, value if escaped else unescape(value), "json-ld", furniture, origin=origin)

    def object(self, pairs):
        # The decoder sees *all* objects, even past the traversal and result limits.
        for name, value in pairs:
            if _key(_term(name)) == _FREE and value is not True and (
                    not isinstance(value, str) or value.strip().lower() not in {"true", "1"}):
                self.limited = True
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate property")
        return obj


# Consume even an unfinished string in one pass. Otherwise every escaped quote in a malformed
# string could cause another scan of the entire suffix. The JSON decoder still rejects it.
_CLEAN = re.compile(r'"(?:[^"\\]++|\\.)*+"?|//[^\r\n]*|/\*.*?\*/|,(?=\s*[\]}])', re.S)
_SEPARATOR = re.compile(r"[\s;,\ufeff]*")


def _invalid_number(_):
    raise ValueError("non-finite number")


def _objects(raw: str, decoder: json.JSONDecoder) -> list:
    raw = raw.strip().removeprefix("<!--").removesuffix("-->")
    raw = _CLEAN.sub(lambda m: m[0] if m[0].startswith('"') else " ", raw)
    values = []
    pos = 0
    while (pos := _SEPARATOR.match(raw, pos).end()) < len(raw):
        if raw[pos] not in "[{" or len(values) >= 256:
            raise ValueError("invalid JSON-LD")
        item, pos = decoder.raw_decode(raw, pos)
        values.append(item)
    return values


def _scripts(root, facts: _Facts):
    budget = 4 * _MAX_SCRIPT
    count = 0
    for script in root.iter("script"):
        if script.get("type", "").partition(";")[0].strip().lower() != "application/ld+json":
            continue
        raw = script.text or ""
        count += 1
        budget -= len(raw)
        if count > 64 or budget < 0:
            facts.limited = True
            break
        if len(raw) > _MAX_SCRIPT:
            facts.limited = True
            continue
        yield script, raw


def _json_ld(root, facts: _Facts):
    # Preserve number spelling, including significant trailing zeroes and exponents.
    decoder = json.JSONDecoder(parse_float=str, parse_int=str, parse_constant=_invalid_number,
                               object_pairs_hook=facts.object)
    for script, raw in _scripts(root, facts):
        escaped = False
        try:
            items = _objects(raw, decoder)
        except (ValueError, RecursionError):
            escaped = True
            try:
                items = _objects(unescape(raw), decoder)
            except (ValueError, RecursionError):
                if _FREE in _key(unescape(raw)):
                    facts.limited = True
                continue
        # Decode even a protected declaration so isAccessibleForFree can still restrict the page.
        if not restricted_metadata(script):
            for item in items:
                facts.visit(item, script, entities=True, escaped=escaped)


def _metadata(root, facts: _Facts):
    for node in root.iter("meta"):
        key, value = next(meta_entries((node,), ("property", "name")))
        key = key.strip()
        if (_key(_term(key.removeprefix("citation_"))) == _FREE
                and value.strip().lower() not in {"true", "1"}):
            facts.limited = True
        if len(key) <= 100 and (match := _META.fullmatch(key)) and not restricted_metadata(node):
            facts.add((match[1][:-1], *match[2].split(":")), value, "meta", origin=node)


_ATTRIBUTES = {"meta": "content", "time": "datetime", "data": "value", "meter": "value", "link": "href",
               "a": "href", "area": "href", "img": "src", "audio": "src", "video": "src", "source": "src"}


def _hidden(node, hidden: set) -> bool:
    return (node in hidden or node.tag in {"head", "input", "textarea", "style", "script", "iframe", "object"}
            or _body_restricted(node, authored=True) or _disclosure_restricted(node)
            or (node.tag == "details" and "open" not in node.attrib))


def _micro_value(node, hidden: set) -> str:
    value = node.get(_ATTRIBUTES.get(node.tag, "content"))
    if value is not None:
        return value
    # Never use text_content() across a hidden descendant or join the two sides of a redaction.
    size = 0
    for i, part in enumerate(node.iter()):
        if i > MAX_VALUE or (i and _hidden(part, hidden)):
            return ""
        size += len(part.text or "") + (len(part.tail or "") if i else 0)
        if size > MAX_VALUE:
            return ""
    return node.text_content()


def _micro_path(node, hidden: set) -> tuple[str, ...]:
    parts = []
    kind = None
    for parent in node.iterancestors():
        # Keep checking visibility above the root of the item.
        if _hidden(parent, hidden) or len(parts) >= _MAX_DEPTH:
            return ()
        if kind is None and ("itemscope" in parent.attrib or "itemtype" in parent.attrib):
            prop = parent.get("itemprop", "").split()
            if not prop:
                kind = _type_name(parent.get("itemtype", "").split())
            else:
                parts.append(_term(prop[0]))
    return (kind, *reversed(parts)) if kind else ()


def _microdata(root, facts: _Facts):
    hidden = None
    for i, node in enumerate(root.iterfind(".//*[@itemprop]")):
        if i >= _MAX_NODES:
            facts.limited = True
            break
        props = [_term(prop) for prop in node.get("itemprop").split()]
        if any(_key(prop) == _FREE for prop in props):
            if (node.get("content") or node.text_content()).strip().lower() not in {"true", "1"}:
                facts.limited = True
        if "itemscope" in node.attrib or len(props) > 8:
            continue
        if hidden is None:
            try:
                hidden = hidden_elements(root)
            except ValueError:
                facts.limited = True
                return
        if _hidden(node, hidden) or not (path := _micro_path(node, hidden)):
            continue
        value = _micro_value(node, hidden)
        for prop in props:
            facts.add((*path, prop), value, "microdata")


def declares_free_page(root, hidden: set) -> bool:
    """A positive declaration must identify the page. A restriction anywhere takes precedence."""
    facts = _Facts()
    declared = False
    try:
        for script, raw in _scripts(root, facts):
            # A damaged or ambiguous script may supply facts but cannot grant access.
            item = json.loads(raw, object_pairs_hook=facts.object, parse_constant=_invalid_number)
            claim = item.get("isAccessibleForFree") if isinstance(item, dict) else None
            if claim is not True and (not isinstance(claim, str) or claim.lower() != "true"):
                continue
            if "@type" in item and not _type_name(item["@type"]).lower().endswith(("article", "webpage")):
                continue
            if not any(node in hidden or _body_restricted(node, authored=True)
                       for node in (script, *script.iterancestors())):
                declared = True
        if not declared or facts.limited:
            return False
        _metadata(root, facts)
        _microdata(root, facts)
        return not facts.limited
    except (ValueError, RecursionError, etree.LxmlError):
        return False


def page_facts(page: ParsedPage) -> tuple[Fact, ...]:
    root = page.root
    if root is None:
        return ()
    facts = _Facts()
    try:
        _json_ld(root, facts)
        _microdata(root, facts)
        _metadata(root, facts)
        result = facts.result(root)
    except (ValueError, RecursionError, etree.LxmlError):
        return ()
    language = root.get("lang") or root.get("{http://www.w3.org/XML/1998/namespace}lang") or ""
    declared = (Fact("html.lang", language.strip(), "meta"),) if _LANGUAGE.fullmatch(language.strip()) else ()
    return declared + result


# Only aliases that are unambiguous in the named position. In particular, a person's or brand's name
# cannot stand for the article or product title.
_ALIASES = {
    "headline": "title", "name": "title", "authorname": "author",
    "publicationdate": "datepublished", "publisheddate": "datepublished", "publishedtime": "datepublished",
    "publishdate": "datepublished", "publishedat": "datepublished",
    "priceamount": "price", "pricecurrency": "currency", "ratingvalue": "rating", "imageurl": "image",
    "brandname": "brand",
}


def _canonical(key):
    return _ALIASES.get(key, key)


def _fields(fact: Fact):
    """Candidate schema paths, from the full path down to the shortest safe name."""
    parts = tuple(_key(p) for p in fact.name.split(".") if not p.isdecimal())
    if not parts or len(parts) > _MAX_DEPTH or _FURNITURE.intersection(parts) or _PROSE.intersection(parts):
        return
    path = parts[1:] if len(parts) > 1 else parts
    leaf = _canonical(path[-1])
    for start in range(len(parts) - 1):
        yield (*parts[start:-1], leaf)
    if len(path) == 1:
        yield ("datepublished" if parts[0] == "citation" and leaf == "date" else leaf,)
    elif path[-2:] == ("price", "amount"):
        yield ("price",)
    elif path[-2:] in {("author", "name"), ("brand", "name"), ("image", "url"), ("image", "contenturl")}:
        yield (path[-2],)
    elif leaf not in {"title", "url"}:
        yield (leaf,)


def fill_by_name(paths: Iterable[tuple[str, ...]], facts: Sequence[Fact]) -> dict[tuple[str, ...], Fact]:
    """The fields, given by their names from the outermost in, that one distinct value answers. Whether it has the right
    type is for the caller to check: a conflict must not be settled by dropping the value that does not fit."""
    index = defaultdict(list)
    for fact in facts[:MAX_FACTS]:
        if 0 < len(fact.value) <= MAX_VALUE and len(fact.name) <= MAX_VALUE:
            for field in set(_fields(fact)):
                index[field].append(fact)
    found = {}
    for path in paths:
        *parents, name = map(_key, path)
        matches = index.get((*parents, _canonical(name)), ())
        # Two entries in the same list can even have the same value. They are still distinct items.
        if len({m.value for m in matches}) == 1 and len({m.where for m in matches}) == len(matches):
            found[path] = matches[0]
    return found
