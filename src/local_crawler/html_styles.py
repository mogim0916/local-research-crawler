"""Which parts of a page its own stylesheets hide from a visitor with an ordinary window.

This follows the cascade as far as visibility needs it: only the properties that hide something, only the rules that
apply in a window 1280 px wide, and of two rules for one element the one that a browser would use. A selector that
needs a script, a pointer or a pseudo-class is passed over. Nothing outside the page is loaded.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .html_dom import MOTION_MARKS, OPENED, _prose_size

WIDTH, HEIGHT = 1280, 800
MAX_CSS = 16 * 1024 * 1024
# The most seen on 2,317 real pages was 1,394 rules and 36,124 comparisons of an element with a part of a selector.
_MAX_RULES = 50_000
_MAX_STEPS = 500_000
_MAX_NESTING = 64

_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
_BRACE = re.compile(r"([{}])")
_INTERESTING = re.compile(r"(?:display|visibility|opacity|filter)\s*:", re.I)
_DECLARATION = re.compile(
    r"(?:^|(?<=;))\s*(display|visibility|content-visibility|opacity|(?:-webkit-)?filter)\s*:\s*([^;]*)", re.I)
_MOTION = re.compile(r"(?:^|(?<=;))\s*(?:-webkit-)?(?:transform|translate|scale|rotate|transition|will-change)"
                     r"[\w-]*\s*:", re.I)      # not animation: nobody saw its last frame
_OVERLAY = re.compile(r"(?:^|(?<=;))\s*(?:position\s*:\s*(?:absolute|fixed)|pointer-events\s*:\s*none)", re.I)
_ENTRANCE = re.compile(r"(?:^|\s)(?:wow|aos-|reveal|scroll-?reveal|(?:js-)?(?:fade|slide)-?(?:in|up)|animate-on-scroll)", re.I)
_BLUR = re.compile(r"\bblur\s*\(\s*(?!0*\.?0*(?:[a-z]+)?\s*\))", re.I)
_IDENT = r"(?:[a-zA-Z0-9_-]|[^\x00-\x7f]|\\[0-9a-fA-F]{1,6}+[ \t\n]?+|\\[^\n0-9a-fA-F])++"
_COMPOUND = re.compile(rf"(\*|{_IDENT})?((?:[.#]{_IDENT}|\[[^\]\[]*\]|:root|:host)*)")
_PART = re.compile(rf"([.#])({_IDENT})|\[\s*({_IDENT})\s*(?:([~|^$*]?=)\s*(\"[^\"]*\"|'[^']*'|{_IDENT})\s*[iIsS]?\s*)?\]")
_PSEUDO = re.compile(r":([a-zA-Z-]+)(?:\(((?:[^()]|\([^()]*\))*)\))?")
_CHOICE = re.compile(rf"(\*|{_IDENT})?((?:[.#]{_IDENT}|\[[^\]\[]*\]|{_PSEUDO.pattern})*)")
_TOKEN = re.compile(rf"{_PART.pattern}|{_PSEUDO.pattern}")
_PLACE = re.compile(r"(first|last|only|nth|nth-last)-(child|of-type)")
_NTH = re.compile(r"\s*(?:(even)|(odd)|([+-]?\d*)n\s*(?:([+-])\s*(\d+))?|([+-]?\d+))\s*", re.I)
_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\n]?|(.))")
_STEP = re.compile(r"\s*([>+~])\s*|\s+")


def hidden_elements(root) -> set:
    """Every element that a stylesheet inside this page hides, or ValueError when there is too much of it."""
    rules = _Rules(root)
    hidden = rules.hidden()
    # A visible control opens it.
    for panel in root.xpath(f"//*[@{OPENED}]") if hidden else ():
        inside = [node for node in panel.iter("*") if node in hidden]
        size = _prose_size(panel) if inside else 0
        hidden.difference_update([node for node in inside if 2 * _prose_size(node) >= size])
    # Or it is the page itself, which fades in after loading.
    if fades := rules.fades & hidden:
        body = root.find("body")
        whole = _prose_size(body if body is not None else root)
        for node in fades:
            size = _prose_size(node)
            if size >= 200 and size >= 4 * (whole - size):
                hidden.discard(node)
    return hidden


@dataclass(frozen=True, slots=True)
class _Compound:
    tag: str = ""
    identifier: str = ""
    classes: frozenset = frozenset()
    attributes: tuple = ()
    tests: tuple = ()       # what pseudo-classes ask: functions of the matcher and the element

    def matches(self, node) -> bool:
        attrib = node.attrib
        if self.tag and node.tag != self.tag or self.identifier and attrib.get("id") != self.identifier:
            return False
        if self.classes and not self.classes.issubset(attrib.get("class", "").split()):
            return False
        return all(_attribute_matches(attrib.get(name), sign, value) for name, sign, value in self.attributes)


def _attribute_matches(found, sign: str, value: str) -> bool:
    if found is None:
        return False
    if not sign:
        return True
    if sign == "=":
        return found == value
    if not value:
        return False
    if sign == "~=":
        return value in found.split()
    if sign == "|=":
        return found == value or found.startswith(value + "-")
    return found.startswith(value) if sign == "^=" else found.endswith(value) if sign == "$=" else value in found


@dataclass(slots=True)
class _Rule:
    steps: list             # [compound, sign, compound, …], the element itself last
    layer: float            # its place among the layers: rules outside every layer come last
    weight: tuple           # specificity and order
    states: dict            # property -> (important, hides)
    enters: bool            # it starts transparent and is set to move


class _Matcher:
    """One selector and many elements. What an ancestor or a sibling answered once is not asked again."""

    def __init__(self, steps: list, budget: list):
        self.steps, self.budget, self.known = steps, budget, {}
        self.inner, self.places = {}, {}

    def fits_inner(self, node, steps: list) -> bool:
        """The same question for a selector within this one."""
        if (matcher := self.inner.get(id(steps))) is None:
            matcher = self.inner[id(steps)] = _Matcher(steps, self.budget)
        return matcher.fits(node)

    def place(self, node, of_type: bool, from_end: bool) -> int:
        """Which child of its parent an element is, counted from 1."""
        if (parent := node.getparent()) is None:
            return 1
        if (places := self.places.get((parent, of_type, from_end))) is None:
            places, counts = {}, {}
            for child in parent.iterchildren("*", reversed=from_end):
                kind = child.tag if of_type else ""
                places[child] = counts[kind] = counts.get(kind, 0) + 1
            self.budget[0] -= len(places)
            self.places[parent, of_type, from_end] = places
        return places[node]

    def fits(self, node, last: int | None = None) -> bool:
        """Whether the selector up to its part `last` means this element."""
        last = len(self.steps) - 1 if last is None else last
        self.budget[0] -= 1
        if self.budget[0] < 0:
            raise ValueError("The styles of this page take too long to follow.")
        compound = self.steps[last]
        if not compound.matches(node) or not all(test(self, node) for test in compound.tests):
            return False
        if not last:
            return True
        sign = self.steps[last - 1]
        further = _parent if sign in " >" else _sibling
        other = further(node)
        if sign in ">+":
            return other is not None and self.fits(other, last - 2)
        passed, found = [], False
        while other is not None:
            if (known := self.known.get((other, last))) is not None:
                found = known
                break
            passed.append(other)
            if self.fits(other, last - 2):
                found = True
                break
            other = further(other)
        for other in passed:
            self.known[other, last] = found     # this one fits, or one beyond it
        return found


def _parent(node):
    return node.getparent()


def _sibling(node):
    node = node.getprevious()
    while node is not None and not isinstance(node.tag, str):
        node = node.getprevious()
    return node


@dataclass(slots=True)
class _Index:
    """The elements that a rule may mean, found by the rarest thing its last part names."""

    by_id: dict = field(default_factory=dict)
    by_class: dict = field(default_factory=dict)
    by_tag: dict = field(default_factory=dict)
    everything: list = field(default_factory=list)

    @classmethod
    def of(cls, nodes):
        index = cls()
        for node in nodes:
            index.everything.append(node)
            index.by_tag.setdefault(node.tag, []).append(node)
            if identifier := node.get("id"):
                index.by_id.setdefault(identifier, []).append(node)
            for name in set(node.get("class", "").split()):
                index.by_class.setdefault(name, []).append(node)
        return index

    def candidates(self, compound: _Compound):
        if compound.identifier:
            return self.by_id.get(compound.identifier, ())
        if compound.classes:
            return min((self.by_class.get(name, ()) for name in compound.classes), key=len)
        return self.by_tag.get(compound.tag, ()) if compound.tag else self.everything


class _Rules:
    def __init__(self, root):
        self.root, self.rules, self.layers = root, [], {}
        self.fades: set = set()     # hidden, but not taken out of the page
        size = 0
        for sheet in root.iter("style"):
            if (sheet.get("type", "text/css").strip().lower() not in {"", "text/css"}
                    or any(node.tag in {"code", "pre", "math", "template", "noscript", "textarea"}
                           for node in sheet.iterancestors())
                    or _media_applies(sheet.get("media", "")) is not True):
                continue
            css = sheet.text or ""
            size += len(css)
            if size > MAX_CSS:
                raise ValueError("The page holds too much CSS to read.")
            if _INTERESTING.search(css):
                self._read(_COMMENT.sub("", css))

    def _read(self, css: str) -> None:
        # Each entry: the text before the brace, whether the rules inside apply, their layer, own declarations.
        stack = [["", True, None, []]]
        pieces = _BRACE.split(css)      # text, brace, text, brace, …, text
        for text, brace in zip(pieces[::2], pieces[1::2]):
            if brace == "{":
                if len(stack) > _MAX_NESTING:
                    raise ValueError("The page nests its CSS too deeply to read.")
                before, _, prelude = text.rpartition(";")
                prelude = prelude.strip()
                outer = stack[-1]
                outer[3].append(before + ";")
                applies, layer = outer[1], outer[2]
                if prelude.startswith("@"):
                    word, _, condition = prelude[1:].partition(" ")
                    word = word.partition("(")[0].lower()
                    if word == "media":
                        applies = applies and _media_applies(prelude[6:]) is True
                    elif word == "supports":
                        applies = applies and not condition.strip().lower().startswith("not")
                    elif word == "layer":
                        layer = (layer or ()) + (condition.strip(),)
                    else:
                        applies = False
                elif outer[0] and not outer[0].startswith("@"):
                    applies = False     # a rule inside a rule needs its parent's selector
                stack.append([prelude, applies, layer, []])
                continue
            if len(stack) == 1:
                continue
            prelude, applies, layer, own = stack.pop()
            if applies and prelude and not prelude.startswith("@"):
                own.append(text)
                declarations = "".join(own)
                if _INTERESTING.search(declarations):
                    enters = _MOTION.search(declarations) is not None and not _OVERLAY.search(declarations)
                    self._add(prelude, _states(declarations), layer, enters)

    def _add(self, prelude: str, states: dict, layer, enters: bool) -> None:
        if not states:
            return
        place = math.inf if layer is None else self.layers.setdefault(layer, len(self.layers))
        for selector in _split(prelude):
            steps = _selector(selector)
            if steps is None:
                continue
            compounds = steps[::2]
            weight = (sum(bool(part.identifier) for part in compounds),
                      sum(len(part.classes) + len(part.attributes) for part in compounds),
                      sum(bool(part.tag) for part in compounds), len(self.rules))
            self.rules.append(_Rule(steps, place, weight, states, enters))
            if len(self.rules) > _MAX_RULES:
                raise ValueError("The page holds too many CSS rules to read.")

    def hidden(self) -> set:
        hiding = [rule for rule in self.rules if any(hides for _, hides in rule.states.values())]
        if not hiding:
            return set()
        best = {}
        index, budget = _Index.of(self.root.iter("*")), [_MAX_STEPS]
        for rule in hiding:
            matcher = _Matcher(rule.steps, budget)
            for node in index.candidates(rule.steps[-1]):
                if matcher.fits(node):
                    _keep_stronger(best.setdefault(node, {}), rule)
        if not best:
            return set()
        index = _Index.of(best)
        for rule in self.rules:
            if any(not hides for _, hides in rule.states.values()):
                matcher = _Matcher(rule.steps, budget)
                for node in index.candidates(rule.steps[-1]):
                    if matcher.fits(node):
                        _keep_stronger(best[node], rule)
        hidden = set()
        for node, found in best.items():
            for name, (important, hides) in _states(node.get("style", "")).items():
                if name in found and not hides and (important or not found[name][0][0]):
                    del found[name]     # the element's own style shows it
            causes = {name: enters for name, (_, hides, enters) in found.items() if hides}
            if "display" not in causes and "filter" not in causes:
                if not causes or (causes.keys() <= {"opacity", "visibility"} and "opacity" in causes and all(causes.values())
                                  or any(name in node.attrib for name in MOTION_MARKS)
                                  or _ENTRANCE.search(node.get("class", ""))):
                    continue
                self.fades.add(node)
            hidden.add(node)
        return hidden


def _keep_stronger(found: dict, rule: _Rule) -> None:
    for name, (important, hides) in rule.states.items():
        # A later layer wins, but among important declarations an earlier one does.
        weight = (important, -rule.layer if important else rule.layer, *rule.weight)
        if name not in found or weight >= found[name][0]:
            found[name] = (weight, hides, rule.enters)


def _states(declarations: str) -> dict:
    """What a list of declarations says about visibility: property -> (important, hides)."""
    states = {}
    for name, value in _DECLARATION.findall(declarations):
        name, value = name.lower().removeprefix("-webkit-"), value.strip().lower()
        important = value.endswith("important")
        value = value.partition("!")[0].strip()
        if important < states.get(name, (False,))[0]:
            continue
        if name == "display":
            hides = value == "none"
        elif name == "visibility":
            hides = value in {"hidden", "collapse"}
        elif name == "content-visibility":
            hides = value == "hidden"
        elif name == "opacity":
            try:
                hides = float(value.rstrip("%")) == 0
            except ValueError:
                continue
        else:
            hides = _BLUR.search(value) is not None
        states[name] = (important, hides)
    return states


# ---- Selectors ----

def _split(prelude: str) -> list[str]:
    if "(" not in prelude:
        return prelude.split(",")
    parts, depth, start = [], 0, 0
    for at, char in enumerate(prelude):
        depth += (char == "(") - (char == ")")
        if char == "," and not depth:
            parts.append(prelude[start:at])
            start = at + 1
    return [*parts, prelude[start:]]


def _selector(text: str, *, pseudo: bool = False) -> list | None:
    """The parts of a selector, or None when it needs more than names, classes, ids and attributes.

    With `pseudo`, the pseudo-classes about an element's place among its siblings, :empty, :not() and :is() count too.
    """
    text = text.strip()
    if not text or len(text) > 1024:
        return None
    steps, at, grammar = [], 0, _CHOICE if pseudo else _COMPOUND
    while True:
        found = grammar.match(text, at)
        if found.end() == at or len(steps) > 64:
            return None
        steps.append(_compound(found, pseudo))
        at = found.end()
        if steps[-1] is None or at == len(text) and ":host" in found[2]:
            return None     # it cannot be read, or means the element around this shadow tree
        if at == len(text):
            return steps
        step = _STEP.match(text, at)
        if step is None or step.end() == len(text):
            return None
        steps.append(step[1] or " ")
        at = step.end()


def _compound(found, pseudo: bool) -> _Compound | None:
    if _TOKEN.sub("", found[2]):
        return None
    tag = "" if found[1] in {None, "*"} else _plain(found[1]).lower()
    identifier, classes, attributes, tests = "", set(), [], []
    for sign, name, attribute, operator, value, kind, argument in _TOKEN.findall(found[2]):
        if sign == "#":
            identifier = _plain(name)
        elif sign == ".":
            classes.add(_plain(name))
        elif attribute:
            value = value[1:-1] if value[:1] in {'"', "'"} else _plain(value)
            attributes.append((_plain(attribute).lower(), operator, value))
        elif kind == "root":
            tag = "html"
        elif pseudo:
            tests.append(_pseudo_test(kind.lower(), argument))
    return None if None in tests else _Compound(tag, identifier, frozenset(classes), tuple(attributes), tuple(tests))


def _pseudo_test(kind: str, argument: str):
    """The question of one pseudo-class as a function of (matcher, element); None for one that is not known."""
    if kind in {"not", "is", "where"}:
        choices, wanted = [_selector(part, pseudo=True) for part in _split(argument)], kind != "not"
        if None in choices:
            return None
        return lambda matcher, node: any(matcher.fits_inner(node, steps) for steps in choices) == wanted
    if kind == "empty" and not argument:
        return lambda matcher, node: not (node.text or "").strip() and not any(
            isinstance(child.tag, str) or (child.tail or "").strip() for child in node)
    place, formula = _PLACE.fullmatch(kind), _NTH.fullmatch(argument or "1")
    if not place or not formula or bool(argument) != place[1].startswith("nth"):
        return None
    even, odd, every, sign, rest, exact = formula.groups()
    if even or odd:
        every, start = 2, 1 if odd else 0
    elif exact:
        every, start = 0, int(exact)
    else:
        every, start = int(every + "1" if every in {"", "+", "-"} else every), int((sign or "") + (rest or "0"))
    ends = {"only": (False, True), "last": (True,), "nth-last": (True,)}.get(place[1], (False,))

    def test(matcher, node) -> bool:
        for from_end in ends:
            distance = matcher.place(node, place[2] == "of-type", from_end) - start
            if distance if not every else distance % every or distance // every < 0:
                return False
        return True

    return test


def _plain(name: str) -> str:
    if "\\" not in name:
        return name
    return _ESCAPE.sub(lambda found: chr(min(int(found[1], 16), 0x10FFFF) or 0xFFFD) if found[1] else found[2], name)


# ---- Media ----

_LENGTH = r"([\d.]+)\s*(px|r?em)?"
_FEATURE = re.compile(rf"\(\s*(?:(min|max)-(width|height)\s*:\s*{_LENGTH}|([a-z-]+)\s*:\s*([a-z-]+))\s*\)\Z")
_RANGE = re.compile(rf"\(\s*(?:{_LENGTH}\s*(<=?|>=?)\s*)?(width|height)\s*(?:(<=?|>=?)\s*{_LENGTH}\s*)?\)\Z")
_SETTINGS = {
    ("orientation", "landscape"): True, ("orientation", "portrait"): False,
    ("prefers-reduced-motion", "no-preference"): True, ("prefers-reduced-motion", "reduce"): False,
    ("prefers-color-scheme", "light"): True, ("prefers-color-scheme", "dark"): False,
    ("hover", "hover"): True, ("hover", "none"): False, ("any-hover", "hover"): True, ("any-hover", "none"): False,
    ("pointer", "fine"): True, ("pointer", "coarse"): False, ("scripting", "enabled"): True,
    ("scripting", "none"): False, ("display-mode", "browser"): True,
}


def _media_applies(condition: str) -> bool | None:
    """Whether a media condition holds for an ordinary window. None when that cannot be told."""
    condition = " ".join(condition.lower().split())
    if len(condition) > 2_000:
        return None
    answers = [_query_applies(part) for part in condition.split(",")]
    return True if True in answers else None if None in answers else False


def _query_applies(query: str) -> bool | None:
    query = query.strip()
    if query.startswith("not "):
        inner = _query_applies(query[4:])
        return None if inner is None else not inner
    answers = [_feature_applies(part.strip()) for part in re.split(r" and |(?<=\))and ", query)]
    return False if False in answers else None if None in answers else True


def _feature_applies(part: str) -> bool | None:
    part = part.removeprefix("only ").strip()
    if part in {"", "all", "screen"}:
        return True
    if part in {"print", "speech", "tv", "handheld", "projection"}:
        return False
    if found := _FEATURE.match(part):
        if found[1]:
            size, limit = WIDTH if found[2] == "width" else HEIGHT, _pixels(found[3], found[4])
            return None if limit is None else size >= limit if found[1] == "min" else size <= limit
        return _SETTINGS.get((found[5], found[6]))
    if found := _RANGE.match(part):
        size, low, high = WIDTH if found[4] == "width" else HEIGHT, True, True
        if found[3]:
            limit = _pixels(found[1], found[2])
            low = limit is not None and _compare(limit, found[3], size)
        if found[5]:
            limit = _pixels(found[6], found[7])
            high = limit is not None and _compare(size, found[5], limit)
        return low and high
    return None


def _pixels(number: str, unit: str | None) -> float | None:
    try:
        return float(number) * (16 if unit in {"em", "rem"} else 1)
    except ValueError:
        return None


def _compare(left: float, sign: str, right: float) -> bool:
    return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[sign]
