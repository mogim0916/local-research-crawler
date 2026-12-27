"""Source-coordinate checks for application labels, comparisons and sibling roles."""

from collections import defaultdict
import re

from ._query_scope import scope_labels
from .query_polarity import positive_index_text


# A quoted title, destination or inline example is not a change of subject.
_INLINE = re.compile(
    r"\[[^\]\n]{0,300}\]\([^\n)]{0,2048}\)|\x60[^\x60\n]{0,300}\x60|<[^>\n]{1,300}>"
    r"|“[^”\n]{0,300}”|\"[^\"\n]{0,300}\""
)
_VERSION_SUFFIX = re.compile(
    r"(?<!\w)(?:v|version\s+)\d+\.\d+(?:\.\d+)?"
    r"(?P<suffix>부터|까지|에서는?|에|의|은|는|로)(?![가-힣])",
    re.I,
)


def mask_examples(text):
    return _INLINE.sub(lambda m: " " * len(m[0]), text)


def source_labels(text, kinds, offset=0):
    """Match on NFC but preserve case for name patterns and offsets in the original."""
    if not kinds:
        return
    visible = mask_examples(text)
    if "version" in kinds:
        visible = _VERSION_SUFFIX.sub(
            lambda m: m[0][: -len(m["suffix"])] + " " * len(m["suffix"]), visible
        )
    # The shared matcher maps NFC labels back to original code points.
    yield from scope_labels(visible, kinds, offset=offset)


def comparison_pairs(plan, requested):
    """Only bind repeated groups explicitly given together, never a cross product."""
    axes = [kind for kind, values in requested.items() if len(values) == 2]
    if len(axes) < 2 or not plan.comparison_requested:
        return ()
    occurrences = defaultdict(list)
    for kind, value, span in scope_labels(plan.raw_query, axes):
        occurrences[kind].append((value, span))
    if not all(
        len(occurrences[kind]) == 2 and {value for value, _ in occurrences[kind]} == requested[kind]
        for kind in axes
    ):
        return ()
    end = max(occurrences[kind][0][1][1] for kind in axes)
    start = min(occurrences[kind][1][1][0] for kind in axes)
    if end >= start or not re.search(
        r"와|과|대비|및|,|\b(?:vs|versus|and|to)\b", plan.raw_query[end:start], re.I
    ):
        return ()
    return tuple({kind: occurrences[kind][side][0] for kind in axes} for side in (0, 1))


def matches_pair(evidence, pairs):
    return any(
        all(
            [item["value"] for item in evidence if item["kind"] == kind] == [value]
            for kind, value in pair.items()
        )
        for pair in pairs
    )


# These are contrasting authored labels, not authenticity judgments. A single
# heading or a mention in the body is never enough to enable the distinction.
_ROLE_PAIRS = (
    ("원전", "해설"),
    ("원작", "영화판"),
    ("사회운동", "신체운동"),
)
_ROLE = re.compile(
    r"(?<![가-힣])(?:원전|해설|원작|영화판|사회\s*운동|신체\s*운동)"
    r"(?=(?:의|에서|은|는|과|와|을|를)?(?![가-힣]))"
)


def requested_roles(plan):
    wanted = {
        re.sub(r"\s", "", mark[0])
        for source in (plan.raw_query, " ".join(plan.context_terms), *plan.must_include)
        if _ROLE.search(source)
        for mark in _ROLE.finditer(positive_index_text(source, plan))
    }
    for pair in _ROLE_PAIRS:
        sides = wanted.intersection(pair)
        if len(sides) == 1 or len(sides) == 2 and plan.comparison_requested:
            return pair, sides
    return None


def sibling_roles(markdown, rows, pair, excluded):
    """Use actual parent positions, not repeated heading names or the page title."""
    stack, siblings = [], defaultdict(list)
    for row in rows:
        if not row.heading_path:
            continue
        first = markdown[row.start : row.end].partition("\n")[0]
        prefix = re.match(r"^ {0,3}(#{1,6})[ \t]+", first)
        level = len(prefix[1]) if prefix else len(row.heading_path)
        while stack and stack[-1][0] >= level:
            stack.pop()
        group = (stack[-1][1] if stack else None, level)
        stack.append((level, row.start))
        if any(a < row.start + len(first) and b > row.start for a, b in excluded):
            continue
        labels = [(re.sub(r"\s", "", m[0]), m) for m in _ROLE.finditer(mask_examples(first))]
        if len(labels) == 1 and labels[0][0] in pair:
            value, mark = labels[0]
            siblings[group].append(
                (row.start, value, [row.start + mark.start(), row.start + mark.end()])
            )
    return {
        position: {
            value: {"kind": "source_role", "value": value, "char_range": span, "source": "heading"}
        }
        for entries in siblings.values()
        if len({value for _, value, _ in entries}) == 2
        for position, value, span in entries
    }
