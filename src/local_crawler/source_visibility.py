"""Conservative visibility checks for tables and embedded images in saved HTML."""

import re

from .errors import VisualUnavailable
from .html_visibility import _body_blurred, _disclosure_restricted

_CSS_HIDE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|"
    r"content-visibility\s*:\s*hidden)\b", re.I,
)
_CSS_ZERO_OPACITY = re.compile(r"(?:^|;)\s*opacity\s*:\s*0(?:\.0*)?(?![.\d])\b", re.I)
_CSS_COMMENT_MARKER = re.compile(r"/\*|\*/")
_CSS_COMBINATORS = {">": "/", "+": "/following-sibling::*[1]/self::", "~": "/following-sibling::"}
_CSS_SIMPLE = re.compile(r"(?P<tag>[a-z][\w-]*|\*)?(?P<qualifiers>(?:[.#][\w-]+|\[[\w-]+\])*)", re.I)
_CSS_KEYFRAMES = re.compile(r"@(?:-webkit-)?keyframes\s+\S", re.I)
_RESTRICTED_HINTS = re.compile(
    r"(?:^|[\s_\-])(?:spoiler|blur(?:red)?|paywall|private|subscription|"
    r"restricted|concealed|collapsed|locked|hide|hidden)(?:$|[\s_\-])", re.I,
)


def _style_blocks(fragments):
    depth = 0
    for previous, body in zip(fragments, fragments[1:]):
        depth = max(0, depth - previous.count("}"))
        yield previous.rsplit("}", 1)[-1], body.partition("}")[0], depth
        depth += 1


def _static_hide_rules(tree):
    """Every selector that may hide something, under whatever condition. An image must match none of them."""
    retained = 0
    rules = []
    for style in tree.iter("style"):
        if (style.get("type", "text/css").strip().lower() not in {"", "text/css"}
                or any(node.tag in {"code", "pre", "math", "template", "noscript", "textarea"}
                       for node in style.iterancestors())):
            continue
        css = style.text or ""
        retained += len(css)
        if retained > 256 * 1024:
            raise VisualUnavailable("unverified_source_scope")
        clean = []
        cursor, commenting = 0, False
        for marker in _CSS_COMMENT_MARKER.finditer(css):
            if not commenting and marker[0] == "/*":
                clean.append(css[cursor:marker.start()])
                commenting = True
            elif commenting and marker[0] == "*/":
                cursor = marker.end()
                commenting = False
        if commenting:
            raise VisualUnavailable("unverified_source_scope")
        clean.append(css[cursor:])
        keyframe_depth = None
        for selector, declarations, depth in _style_blocks("".join(clean).split("{")):
            if keyframe_depth is not None and depth <= keyframe_depth:
                keyframe_depth = None
            if _CSS_KEYFRAMES.match(selector.lstrip()):
                keyframe_depth = depth
            if keyframe_depth is not None:
                continue  # Keyframe steps are animation offsets, never element selectors.
            if (_CSS_HIDE.search(declarations) or _body_blurred(declarations)
                    or _CSS_ZERO_OPACITY.search(declarations)):
                rules.extend(selector.split(","))
                if len(rules) > 512:
                    raise VisualUnavailable("unverified_source_scope")
    return rules


def _static_selector_path(selector):
    if len(selector) > 1024:
        return None
    subjects = re.split(r"\s*([>+~])\s*|\s+", selector.strip())
    if len(subjects) > 32:
        return None
    path = "//"
    for subject in filter(None, subjects):
        if subject in _CSS_COMBINATORS:
            if path.endswith(("/", "::")):
                return None
            path += _CSS_COMBINATORS[subject]
            continue
        match = _CSS_SIMPLE.fullmatch(subject)
        if match is None or not subject.isascii():
            return None
        if not path.endswith(("/", "::")):
            path += "//"
        path += (match["tag"] or "*").lower()
        for term in re.findall(r"[.#][\w-]+|\[[\w-]+\]", match["qualifiers"]):
            if term.startswith("."):
                path += f"[contains(concat(' ', normalize-space(@class), ' '), ' {term[1:]} ')]"
            elif term.startswith("#"):
                path += f"[@id='{term[1:]}']"
            else:
                path += f"[@*[name()='{term[1:-1]}']]"
    return None if path.endswith(("/", "::")) else path


def _possibly_hidden(tree) -> tuple[set, list[str]]:
    """What the page's own rules may hide, and the selectors that cannot be followed in the original tree.

    This is stricter than `html_styles`: no later rule and no condition makes an image visible again.
    """
    hidden, uncertain = set(), []
    for selector in dict.fromkeys(_static_hide_rules(tree)):
        if path := _static_selector_path(selector):
            hidden.update(tree.xpath(path))
        else:
            uncertain.append(selector)
    return hidden, uncertain


def _style_can_hide(ancestry, selectors) -> bool:
    """Reject potential static hide rules on the image or an ancestor.

    Match the rule's subject conservatively. The captured HTML provides no
    computed style, so a possible match is enough to withhold that asset.
    """
    for selector in selectors:
        subject = re.split(r"[\s>+~]+", selector.strip())[-1]
        # Attribute expressions and pseudo-classes can further narrow a match.
        # Keep the simple subject before them as an upper bound.
        subject = re.sub(r"\[([\w-]+)[^\]]*\]", r"[\1]", subject.split(":", 1)[0])
        match = _CSS_SIMPLE.fullmatch(subject)
        if match is None or not subject:
            return True
        tag = (match["tag"] or "*").lower()
        for node in ancestry:
            classes = node.get("class", "").split()
            if tag not in ("*", node.tag):
                continue
            if all((term[0] == "." and term[1:] in classes)
                   or (term[0] == "#" and term[1:] == node.get("id"))
                   or (term[0] == "[" and term[1:-1] in node.attrib)
                   for term in re.findall(r"[.#][\w-]+|\[[\w-]+\]", match["qualifiers"])):
                return True
    return False


def _disclosure_image_eligible(ancestry) -> bool:
    return (
        not any(_disclosure_restricted(node) for node in ancestry)
        and not any(_RESTRICTED_HINTS.search(node.get(attr, "")) for node in ancestry
                    for attr in ("class", "id") if node.tag != "details")
    )
