"""Word formulas (OMML, ECMA-376 part 1, 22.1) as LaTeX. What has no certain LaTeX form raises `Uncertain`."""

from __future__ import annotations

import re


class Uncertain(ValueError):
    """The formula uses something that this module does not know."""


_ESCAPES = str.maketrans({"\\": r"\backslash ", "{": r"\{", "}": r"\}", "%": r"\%", "#": r"\#", "&": r"\&", "_": r"\_",
                          "$": r"\$", "^": r"\hat{}", "~": r"\sim ", "<": r"\lt ", ">": r"\gt ", "\n": " ", "\r": " "})
_NAMES = frozenset("sin cos tan cot sec csc sinh cosh tanh coth arcsin arccos arctan log ln lg exp lim max min sup inf "
                   "limsup liminf det dim ker gcd arg deg Pr hom".split())
_LARGE = {"∑": r"\sum", "∏": r"\prod", "∐": r"\coprod", "∫": r"\int", "∬": r"\iint", "∭": r"\iiint", "∮": r"\oint",
          "⋃": r"\bigcup", "⋂": r"\bigcap", "⋁": r"\bigvee", "⋀": r"\bigwedge"}
_ACCENTS = {"\u0302": "hat", "\u0303": "tilde", "\u0304": "bar", "\u0305": "bar", "\u20d7": "vec", "\u0307": "dot",
            "\u0308": "ddot", "\u030c": "check", "\u0306": "breve", "^": "hat", "~": "tilde", "¯": "bar", "→": "vec"}
_FENCES = {"{": r"\{", "}": r"\}", "‖": r"\|", "⟨": r"\langle ", "⟩": r"\rangle ", "〈": r"\langle ", "〉": r"\rangle ",
           "⌊": r"\lfloor ", "⌋": r"\rfloor ", "⌈": r"\lceil ", "⌉": r"\rceil "}
_OPEN = frozenset(("e", "oMath", "num", "den", "sup", "sub", "deg", "lim", "fName", "ins", "moveTo", "smartTag", "sdt",
                   "sdtContent", "box", "customXml"))
_NOTHING = frozenset(("bookmarkStart", "bookmarkEnd", "proofErr", "commentRangeStart", "commentRangeEnd",
                      "lastRenderedPageBreak"))


def _name(node) -> str:
    return node.tag.rpartition("}")[2]


def _part(node, name: str, aligned: bool = False) -> str:
    found = node.find("{*}" + name)
    return "" if found is None else latex(found, aligned).strip()


def _setting(node, properties: str, name: str) -> str | None:
    """A property of a formula element: None when it is absent, "" when it stands there without a value."""
    found = node.find("{*}%s/{*}%s" % (properties, name))
    if found is None:
        return None
    return next((value for key, value in found.attrib.items() if key.rpartition("}")[2] == "val"), "")


def _off(value: str | None) -> bool:
    return value in {"0", "off", "false"}


def _group(text: str) -> str:
    return text if len(text) == 1 else "{" + text + "}"


def _function(text: str) -> str:
    return "\\" + text if text in _NAMES else text


def _scripts(node) -> str:
    text = ""
    for name, mark in (("sub", "_"), ("sup", "^")):
        if value := _part(node, name):
            text += mark + _group(value)
    return text


def _run(node, aligned: bool) -> str:
    text = ""
    for child in node:
        name = _name(child)
        if name == "t":
            text += child.text or ""
        elif name in {"br", "tab"}:
            text += " "
        elif not name.endswith("Pr") and name not in _NOTHING:
            raise Uncertain(name)
    if aligned:                    # "&" only lines the rows up, "#" sets the number of the formula apart
        text = text.replace("&", "").replace("#", "\u2003")
    if (plain := _setting(node, "rPr", "nor")) is not None and not _off(plain) and re.search(r"[^\W\d_]{2}", text):
        return r"\text{" + re.sub(r"([{}%#&_$])", r"\\\1", text.replace("\\", "")) + "}"
    return text.translate(_ESCAPES)


def _delimited(node) -> str:
    begin, end, separator = (_setting(node, "dPr", name) for name in ("begChr", "endChr", "sepChr"))
    begin, end = "(" if begin is None else begin, ")" if end is None else end
    inner = (_FENCES.get(separator, separator) if separator else "|").join(
        latex(part).strip() for part in node.iterchildren("{*}e"))
    left, right = _FENCES.get(begin, begin), _FENCES.get(end, end)
    if "\\" not in inner and begin and end:
        return left + inner + right
    return rf"\left{left or '.'} {inner} \right{right or '.'}"


def _rows(node, kind: str) -> str:
    if kind == "m":
        rows = [" & ".join(latex(cell).strip() for cell in row.iterchildren("{*}e")) for row in node.iterchildren("{*}mr")]
        return r"\begin{matrix} " + r" \\ ".join(rows) + r" \end{matrix}"
    rows = [latex(row, True).strip() for row in node.iterchildren("{*}e")]
    return rows[0] if len(rows) == 1 else r"\begin{aligned} " + r" \\ ".join(rows) + r" \end{aligned}"


def _structure(node, name: str, aligned: bool) -> str:
    base = _part(node, "e", aligned)
    if name == "f":
        top, bottom, kind = _part(node, "num"), _part(node, "den"), _setting(node, "fPr", "type")
        if kind in {"lin", "skw"}:
            return "{%s}/{%s}" % (top, bottom)
        if kind == "noBar":
            return r"\genfrac{}{}{0pt}{}{%s}{%s}" % (top, bottom)
        return r"\frac{%s}{%s}" % (top, bottom)
    if name in {"sSup", "sSub", "sSubSup"}:
        return _group(_function(base)) + _scripts(node) if base not in _NAMES else _function(base) + _scripts(node)
    if name == "sPre":
        return "{}" + _scripts(node) + _group(base)
    if name == "rad":
        degree = _part(node, "deg")
        return r"\sqrt" + (f"[{degree}]" if degree else "") + "{" + base + "}"
    if name == "nary":
        sign = _setting(node, "naryPr", "chr")
        sign = "∫" if sign is None else sign
        return _LARGE.get(sign, sign) + _scripts(node) + " " + base
    if name == "d":
        return _delimited(node)
    if name == "func":
        return _function(_part(node, "fName")) + " " + base
    if name in {"m", "eqArr"}:
        return _rows(node, name)
    if name in {"limLow", "limUpp"}:
        limit, mark = _part(node, "lim"), "_" if name == "limLow" else "^"
        if base in _NAMES:
            return _function(base) + mark + "{" + limit + "}"
        return r"\%sset{%s}{%s}" % ("under" if name == "limLow" else "over", limit, base)
    if name == "acc":
        sign = _setting(node, "accPr", "chr")
        accent = _ACCENTS.get("\u0302" if sign is None else sign)
        if accent is None:
            raise Uncertain(name)
        return "\\" + accent + "{" + base + "}"
    if name == "bar":
        return (r"\overline{" if _setting(node, "barPr", "pos") == "top" else r"\underline{") + base + "}"
    if name == "groupChr":
        sign = _setting(node, "groupChrPr", "chr")
        if sign not in {None, "⏟", "⏞"}:
            raise Uncertain(name)
        return (r"\overbrace{" if sign == "⏞" else r"\underbrace{") + base + "}"
    if name == "borderBox":
        return r"\boxed{" + base + "}"
    if name == "phant":
        return r"\phantom{" + base + "}" if _off(_setting(node, "phantPr", "show")) else base
    raise Uncertain(name)


def latex(node, aligned: bool = False) -> str:
    """The content of one formula element as LaTeX, without the marks around the formula."""
    text = ""
    for child in node:
        name = _name(child)
        if name == "r":
            text += _run(child, aligned)
        elif name in _OPEN:
            text += latex(child, aligned)
        elif not name.endswith("Pr") and name not in _NOTHING:
            text += _structure(child, name, aligned)
    return text
