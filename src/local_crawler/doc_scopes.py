"""Which year, version, programme or institution a heading or a sentence of a source speaks about."""

from __future__ import annotations

import re

from ._query_scope import ambiguous_academic_lead, mask_scope_references
from ._section_scope import mask_examples, source_labels
from .doc_sections import _blocks, _protected_blocks
from .query_intent import PreparedText, _comparison_query, _opposed_heading, _right_bounded_match, scope_title_matches

_SENTENCE_END = re.compile(r"[.!?。！？](?:[”’\"']?)[ \t\r\n]+(?=\S)")
_SCOPE_BOUNDARY = re.compile(r"[.!?。！？,;，；][”’\"']?[ \t]+|\r?\n+")
_LOCAL_TITLE = re.compile(r"^ {0,3}(?:\*\*(?P<bold>[^*\n]{3,140})\*\*[ \t]*$|"
                          r"\[(?P<link>[^\]\n]{3,140})\]\([^\n]*\)[ \t]*$)")
_CYCLE_LABEL = re.compile(r"^(?:\S+ )?(?:19|20)\d{2}\s*학년도\s+(?:요강\s+문장|수시|정시)(?:\s|$)")
_SCOPE_NOISE = re.compile(r"^(?:copyright\b|all rights reserved\b|footer\b|"
                          r"navigation\b|관련 링크|저작권|ⓒ|©|\[)", re.I)
_ATX_LABEL = re.compile(r"^ {0,3}#{1,6}[ \t]+")
_PROSE_SCOPE_START = re.compile(
    r"^\s*(?:[-*+※•]\s*)?(?:(?:다음으로(?:는)?|다음은|먼저|이어서|참고로|반면|다만|단|한편|이후|"
    r"또한|그러나|이와 달리|지난|in|for|from|since)\s*,?\s+)?", re.I)
_SCOPE_GAP = re.compile(r"(?:학년도|모집|의|수시|정시|[ \t:·—-])*"
                        r"(?:v|version[ \t]+|academic[ \t]+year[ \t:：]+)?", re.I)
_SCOPE_COMPARAND = re.compile(r"^(?:학년도|모집)?(?:(?:과|와)(?:는)?\s+(?:달리|다르게|비교|대조)|보다| 말고)")
_PROSE_LABELS = {"program", "institution", "academic_year", "admission_round", "version", "edition_year"}
_RECORD_FORMAT = re.compile(r"\b(album|single|ep|bootleg)\b", re.I)
_HEADING_LINK = re.compile(r"(?<!!)\[([^\[\]\n]{1,300})\]\([^\n()]{0,2048}\)")


def _opposed_parent(path, alternatives, plan, view, prefix):
    """Apply an established sibling distinction to the child below that label."""

    if prefix and plan.exclude_terms and not _comparison_query(plan):
        label = PreparedText(prefix, markdown=True).literal_view.positive
        if any(_right_bounded_match(label, term, plan) for term in plan.exclude_terms):
            return True
    if not alternatives:
        return False
    return any(_opposed_heading(heading, alternatives, view, plan, ancestor=True)
               for heading in path[:-1])


def _prefix_fits(prefix, section, requested):
    """Do not add back an outer year or role superseded by a nearer label."""
    if not requested:
        return True
    observed = _scope_observations(prefix, requested, 0, "heading")
    return all(values and values.keys() == {item["value"] for item in section.scope if item["kind"] == kind}
               for kind, values in observed.items())


def _scope_observations(label, requested, offset, source):
    observations = {}
    if source in {"heading", "local_title"} or source.startswith("table_"):
        label, blocked = mask_scope_references(label, requested)
        observations.update((kind, {}) for kind in blocked)
    for kind, value, span in source_labels(label, requested, offset):
        observations.setdefault(kind, {}).setdefault(value, {"kind": kind, "value": value,
            "char_range": span, "source": source})
    for value in scope_title_matches(label, requested.get("title", ())):
        observations.setdefault("title", {})[value] = {"kind": "title", "value": value,
            "char_range": [offset, offset + len(label)], "source": source}
    if "record_format" in requested and source != "prose_scope":
        matches = list(_RECORD_FORMAT.finditer(label))
        if matches:
            mark = matches[-1]
            value = mark[0].lower()
            observations["record_format"] = {value: {"kind": "record_format", "value": value,
                "char_range": [offset + mark.start(), offset + mark.end()], "source": source}}
    return observations


def _heading_scopes(markdown, rows, requested, excluded, roles=None):
    """Resolve ancestor headings by depth and preserve their source positions."""
    stack = []
    for section in rows:
        first, separator, rest = markdown[section.start:section.end].partition("\n")
        marker = _ATX_LABEL.match(first)
        if marker:
            offset = marker.end()
            level = first[:offset].count("#")
        elif separator and re.match(r"^ {0,3}(?:={3,}|-{3,})\s*(?:\n|$)", rest):
            level, offset = (1 if rest.lstrip().startswith("=") else 2), 0
        else:
            yield {}
            continue
        label = first[offset:].rstrip(" #\r")
        while stack and stack[-1][0] >= level:
            stack.pop()
        if any(a < section.start + len(first) and b > section.start for a, b in excluded):
            yield {}
            continue
        # Preserve visible heading labels at source offsets without interpreting link URLs.
        label = _HEADING_LINK.sub(lambda m: (" " + m[1]).ljust(len(m[0])), label)
        observed = _scope_observations(mask_examples(label), requested, section.start + offset, "heading")
        if roles and section.start in roles:
            observed["source_role"] = roles[section.start]
        stack.append((level, observed))
        inherited = {}
        for _, observations in stack:
            inherited.update(observations)
        yield inherited


def _prose_scope(prefix, requested, position):
    """Only consecutive subject labels establish scope, not examples elsewhere."""
    if _SCOPE_NOISE.match(prefix.lstrip()) or prefix.lstrip().startswith(("#", ">", "<", "\x60")):
        return {}
    lead = _PROSE_SCOPE_START.match(prefix).end()
    observed = {}
    for kind, value, (left, right) in sorted(
            source_labels(prefix, requested), key=lambda item: item[2][0]):
        if not _SCOPE_GAP.fullmatch(prefix[lead:left]) or kind in observed:
            break
        if _SCOPE_COMPARAND.match(prefix[right:]):
            return {}
        observed[kind] = {value: {"kind": kind, "value": value, "source": "prose_scope",
                                  "char_range": [position + left, position + right]}}
        lead = right
    return observed


def _local_partitions(markdown, section, inherited, requested, excluded):
    """Keep independent authored records and edition/track changes apart."""
    base = dict(inherited)
    active = dict(base)
    start = section.start
    # For fixed requested labels, only nonempty observations depend on source position.
    last_empty_prefix = None
    for left, right in _blocks(markdown, start, section.end):
        body = markdown[left:right]
        label_line, _, continuation = body.partition("\n")
        if ("academic_year" in requested and "|" not in body and not _ATX_LABEL.match(label_line)
                and ambiguous_academic_lead(body)):
            if start < left:
                yield start, left, active
            # Stop after the example, never at a period in an introductory "e.g.".
            end = _SENTENCE_END.search(body, re.search(r"\d", body).end())
            if not end:
                start = right
                continue
            start = left = left + end.end()
            body = markdown[left:right]
            label_line, _, continuation = body.partition("\n")
        title = _LOCAL_TITLE.fullmatch(label_line)
        label = None
        offset = left
        # A linked title is local only when its block contains the attached
        # text, rather than borrowing scope from surrounding navigation.
        if title and (title["bold"] or continuation.startswith(("  ", "\t"))):
            group = "bold" if title["bold"] else "link"
            label, offset = title[group], left + title.start(group)
        elif _CYCLE_LABEL.match(label_line) and not any(symbol in label_line for symbol in "[]|"):
            label = label_line
        elif re.search(r"^\s*(?:\([^)]+\))?(?:19|20)\d{2}\s*학년도", label_line) and len(label_line) < 140:
            if not any(symbol in label_line for symbol in "[]|"):
                label = label_line
        if (label and len(label) <= 140 and not _SCOPE_NOISE.match(label)
                and (title or not _SCOPE_BOUNDARY.search(label) and not re.search(
                    r"학년도(?:와|과)(?:는)?\s+(?:달리|비교|대조)", label))):
            observed = _scope_observations(label, requested, offset, "local_title")
            # Any standalone bold title ends a record when comparing two
            # explicitly named works/editions.
            if observed or title and title["bold"] and "title" in requested:
                if any(a < left + len(label_line) and b > left for a, b in excluded):
                    continue
                same_scope = all(active.get(kind, {}).keys() == values.keys()
                                 for kind, values in observed.items())
                if not same_scope or not observed or title:
                    if start < left:
                        yield start, left, active
                    active = {**base, **observed}
                    start = left
        if not _PROSE_LABELS.intersection(requested):
            continue
        if "|" in body or _protected_blocks(body)[0] or any(a < right and b > left for a, b in excluded):
            continue
        boundaries = [left, *(left + mark.end() for mark in _SCOPE_BOUNDARY.finditer(mask_examples(body))), right]
        for position, limit in zip(boundaries, boundaries[1:]):
            # A comma inside a heading cannot turn an example into a new prose scope.
            if position < left + len(label_line) and _ATX_LABEL.match(label_line):
                continue
            prefix = markdown[position:min(limit, position + 160)]
            if prefix == last_empty_prefix:
                continue
            updates = _prose_scope(prefix, requested, position)
            if not updates:
                last_empty_prefix = prefix
                continue
            if all(active.get(kind, {}).keys() == values.keys() for kind, values in updates.items()):
                continue
            if position > start:
                yield start, position, active
            active = {**active, **updates}
            start = position
    if start < section.end:
        yield start, section.end, active
