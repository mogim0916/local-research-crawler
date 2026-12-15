"""Bounded labels for explicit source scope. Never infer an edition from a posting date."""

from dataclasses import dataclass
from itertools import combinations, islice
import re
import unicodedata

from .korean_match import _source_ranges
from .query_polarity import MAX_DENIED_SPANS, denied_spans


# Keep the matched group small: callers return exactly its position in the source.
_PARTICLE = (
    r"(?:에서(?:는|의|도|만)?|에게|으로|부터|까지|에|의|은|는|이|가|와|과|을|를|도|만|이다|입니다)"
)
_END = rf"(?=$|[^\w]|{_PARTICLE}(?!\w))"
_VERSION = r"\d{1,6}\.\d{1,6}(?:\.\d{1,6})?"
_YEAR = r"(?:19|20)\d{2}"
# A single school year can cross one calendar boundary, including 1999/00.
_YEAR_SPAN = rf"(?:[ \t]*[-–—/][ \t]*({_YEAR}|\d{{2}})(?!\d))?"
_YEAR_KEY = re.compile(rf"({_YEAR}){_YEAR_SPAN}")
_EXAMPLE_PREFIX = re.compile(
    r"(?<!\w)(?:예시|예를[ \t]*들어|예[ \t]*[:：]|(?:for[ \t]+)?example|e\.g\.)[ \t]*[:,：]?[ \t]*$",
    re.I,
)
_EXAMPLE_SUFFIX = re.compile(
    r"^[ \t]*(?:[（(][ \t]*(?:예시|example)[ \t]*[）)]|(?:예시|example)(?=$|[.,;。]))",
    re.I,
)
_EVENT = r"(?:행사|축제|박람회|대회|시상식|전시회|페스티벌|공모전|콘서트|festival|conference)"
_LABELS = {
    "academic_year": re.compile(
        rf"(?<!\d)({_YEAR}){_YEAR_SPAN}(?:[ \t]*(?:학년도|[学學]年度?)|[ \t]+academic[ \t]+year\b)"
        rf"|\bacademic[ \t]+year(?:[ \t]+|[ \t]*[:：][ \t]*)({_YEAR})(?!\d){_YEAR_SPAN}",
        re.I,
    ),
    "edition_year": re.compile(
        rf"(?<![\d-])({_YEAR})(?=[ \t]+(?:edition|admissions|"
        r"guidelines|handbook|policy|rules)\b|[ \t]*년판)",
        re.I,
    ),
    "version": re.compile(
        r"\b(?:(?i:version[ \t]+|v(?=\d))|버전[ \t]*|[A-Z][A-Za-z0-9_+-]{1,60}[ \t]+)"
        rf"({_VERSION})(?!\.\d){_END}"
        rf"|(?<![\w.])({_VERSION})(?=[ \t]*버전{_END})"
    ),
    "institution": re.compile(
        r"(?<![가-힣])([가-힣]{2,20}?대(?:학교?)?)"
        + _END
        + r"|\b(?!(?:Compare|The|At|From|For|And|To|In) )"
        r"((?:[A-Z][a-z]+[ -]){1,4}(?:University|College|Institute))\b"
    ),
    "admission_round": re.compile(r"(?<![가-힣])(수시|정시)(?=모집|요강|전형|" + _END + ")"),
    "program": re.compile(
        r"(?<![가-힣])((?!(?:입학|수시|정시|해당|같은|다른|대입|전체|모집|입시)전형)"
        r"[가-힣]{2,20}전형)"
        + _END
        + r"|\b((?:[A-Z][a-z]+[ -]){1,4}(?:Program|Track|Scholarship))\b"
    ),
    "edition": re.compile(r"(?<!\w)제[ \t]*(\d{1,4})[ \t]*판" + _END),
    "event_edition": re.compile(r"(?<!\w)제[ \t]*(\d{1,5})[ \t]*회" + _END),
    "event_session": re.compile(r"(?<!\d)(\d{1,4})[ \t]*회차" + _END),
    "event_year": re.compile(
        rf"(?<!\d)({_YEAR})(?=년?[ \t]+(?:(?!(?:발표|공고|공지|게시|보도|예고|홍보))"
        rf"[\w-]{{1,20}}[ \t]+){{0,2}}"
        rf"[가-힣]{{0,20}}{_EVENT}{_END})",
        re.I,
    ),
    "effective_year": re.compile(
        rf"(?<!\d)({_YEAR})(?=년[ \t]*(?:\d{{1,2}}월[ \t]*)?"
        r"(?:\d{1,2}일[ \t]*)?(?:부터[ \t]*)?(?:시행|적용|발효))"
    ),
    "adaptation": re.compile(r"(?<![가-힣])(원작|영화판|드라마판|애니메이션판)" + _END),
    "source_role": re.compile(r"(?<![가-힣])(원전|해설)" + _END),
}
_HISTORY = re.compile(r"사료|고전|읍지|역사|원문|사서|실록|문헌|번역|후대|해제|인용")
_NON_SCHOOL = re.compile(r"(?:시대|현대|세대|구조대|부대|원정대|탐험대)$")
_GENERIC_COLLEGE = re.compile(
    r"(?:수도권|지방|전문|국립|사립|지원|해당|우리|의과|공과|전체|일반|전국)대"
)
_ADMISSIONS = re.compile(
    r"학년도|대학|입학|입시|전형|합격|수험|지원|제출|면접|모집|접수|학과|총장|"
    r"원서|요강|서류|등록금|학생|장학|정원|수업|교수|수강|개강|재학|졸업|캠퍼스"
)
_NEGATION = re.compile(
    r"^(?:[을를은는]?[ \t]*(?:제외(?:하고|한)?(?!\w)|빼고|말고)|[이가]?[ \t]+(?:아니라|아닌)(?!\w))"
)
_EXCLUDED_PREFIX = re.compile(r"\b(?:excluding|except|not)[ \t]+(?:version[ \t]+|v)?$", re.I)
# A comparison baseline in an authored label isn't the year the value applies to.
# Keep this separate from the query: the caller may want both sides of a comparison.
_REFERENCE_SUFFIX = re.compile(
    r"^(?:[과와](?:는)?[ \t]*(?:달리|다르게|비교|대조)|[ \t]*대비(?![가-힣])"
    r"|[이가]?[ \t]*(?:아님|아닙니다|아니다)(?![가-힣]))"
)
_JOINT = re.compile(
    r"(?:과|와|및|그리고|또는|혹은)\s|\b(?:and|or|vs|versus)\b"
    r"|에서\s+.{1,60}로\s+(?:바뀌|바뀐|변경|달라)"
    r"|[·→]|\s(?:시|후|뒤|이후)\s+(?:수시|정시)",
    re.I,
)
_PAIR = re.compile(
    rf"(?<![\w.])v?({_VERSION})[ \t]*(?:vs\.?|versus|and|와|과)[ \t]*({_VERSION})(?![\w.])", re.I
)


def _single_year(start, end):
    return not end or str(int(start) + 1).endswith(end)


def academic_year_key(text):
    """Read a bare number or a continuous period only under a year column."""
    match = _YEAR_KEY.fullmatch(text)
    return match[1] if match and _single_year(*match.groups()) else None


def ambiguous_academic_lead(text):
    """Keep a leading example or a multi-year period local to its paragraph."""
    lead = unicodedata.normalize("NFC", text[:192]).lstrip()
    first = next(_labels(lead, {"academic_year"}, mentions=True, source=True), None)
    if first is None or first[1] is not None:
        return False
    prefix = lead[: first[2][0]]
    return not prefix or bool(_EXAMPLE_PREFIX.fullmatch(prefix))


def _labels(text, kinds, *, mentions=False, source=False):
    for kind, pattern in _LABELS.items():
        if kinds is not None and kind not in kinds:
            continue
        for match in pattern.finditer(text):
            group = next(i for i, part in enumerate(match.groups(), 1) if part)
            value = match[group].casefold()
            if kind == "academic_year":
                ambiguous = not _single_year(value, match[group + 1]) or source and (
                    _EXAMPLE_PREFIX.search(text[max(0, match.start() - 48) : match.start()])
                    or _EXAMPLE_SUFFIX.match(text[match.end() : match.end() + 32])
                )
                if mentions:
                    # Mask the entire reference so its second year cannot reappear.
                    # Public scope_labels still gives the exact numeric coordinates.
                    yield kind, None if ambiguous else value, match.span()
                    continue
                if ambiguous:
                    continue
            if kind == "version" and re.match(
                r"(?:Figure|Table|Section|Chapter|Page|Average) ", match[0]
            ):
                continue
            if kind == "institution":
                value = value.removesuffix("학교").removesuffix("학")
                if _GENERIC_COLLEGE.fullmatch(value) or (
                    match[group].endswith("대") and _NON_SCHOOL.search(value)
                ):
                    continue
            yield kind, value, match.span(group)


def _fold_spans(text, spans):
    """Convert NFC indices to NFC/casefold indices once, even for expanding letters."""
    if len(text.casefold()) == len(text):
        return spans
    points = {}
    prev = total = 0
    for pos in sorted({p for span in spans for p in span}):
        total += len(text[prev:pos].casefold())
        points[pos] = total
        prev = pos
    return [(points[left], points[right]) for left, right in spans]


def scope_labels(text, kinds=None, *, offset=0):
    """Return NFC labels and original half-open source positions (including NFD)."""
    normalized = unicodedata.normalize("NFC", text)
    labels = _labels(normalized, kinds)
    if normalized == text:
        for kind, value, (start, end) in labels:
            yield kind, value, [offset + start, offset + end]
        return
    items = list(labels)
    if not items:
        return
    spans = _fold_spans(normalized, [span for _, _, span in items])
    for (kind, value, _), (start, end) in zip(items, _source_ranges(text, spans), strict=True):
        yield kind, value, [offset + start, offset + end]


def _mentions(text, kinds=None, *, source=False):
    # A polarity index is never used as a source offset.
    text = unicodedata.normalize("NFC", text)
    labels = _labels(text, kinds, mentions=True, source=source)
    items = sorted(islice(labels, 1025), key=lambda item: item[2][0])
    # A partial inventory cannot establish a unique conflicting scope.
    if not items or len(items) > 1024:
        return
    denials = denied_spans(text.casefold())
    if len(denials) == MAX_DENIED_SPANS:
        return
    spans = _fold_spans(text, [span for _, _, span in items])
    cursor = 0
    for (kind, value, (start, end)), (left, right) in zip(items, spans, strict=True):
        while cursor < len(denials) and denials[cursor][1] <= left:
            cursor += 1
        denied = cursor < len(denials) and denials[cursor][0] < right
        suffix = text[end : end + 32]
        negative = (
            denied
            or _NEGATION.match(suffix)
            or _EXCLUDED_PREFIX.search(text[max(0, start - 32) : start])
            or (source and _REFERENCE_SUFFIX.match(suffix))
        )
        yield kind, value, (start, end), bool(negative)


def mask_scope_references(text, requested):
    """Suppress non-applying labels only in the index, keeping every source position."""
    if not requested:
        return text, set()
    normalized = unicodedata.normalize("NFC", text)
    spans, blocked = [], set()
    for kind, value, span, denied in _mentions(normalized, requested, source=True):
        if denied or value is None:
            spans.append(span)
            if value is None or value in requested[kind]:
                blocked.add(kind)
    if not spans:
        return text, blocked
    if normalized != text:
        spans = _source_ranges(text, _fold_spans(normalized, spans))
    parts = list(text)
    for left, right in spans:
        parts[left:right] = " " * (right - left)
    return "".join(parts), blocked


def observed_scope(text, kinds, *, requested=None):
    """An empty local set shadows an inherited value explicitly ruled out here."""
    observed = {}
    for kind, value, _, denied in _mentions(text, kinds, source=True):
        if value is None:
            if requested and kind in requested:
                observed.setdefault(kind, set())
        elif not denied:
            observed.setdefault(kind, set()).add(value)
        elif requested and value in requested.get(kind, ()):
            observed.setdefault(kind, set())
    return observed


def _paired_values(labels):
    # A 2027 / B 2026 denotes two pairs. A and B in 2027 and 2026 does not.
    pairs = {}
    for one, two in combinations(sorted({k for k, _ in labels}), 2):
        values = [(k, v) for k, v in labels if k in (one, two)]
        if (
            len(values) < 4
            or len(values) % 2
            or any(a[0] == b[0] for a, b in zip(values, values[1:]))
        ):
            continue
        sides = [dict(values[i : i + 2]) for i in range(0, len(values), 2)]
        if all(len({side[kind] for side in sides}) > 1 for kind in (one, two)):
            pairs[one, two] = {(side[one], side[two]) for side in sides}
    return pairs


@dataclass(frozen=True)
class ScopeRequest:
    wanted: dict[str, set[str]]
    excluded: dict[str, set[str]]
    conflicts: dict[str, list[str]]
    pairs: dict[tuple[str, str], set[tuple[str, str]]]

    @property
    def kinds(self):
        return self.wanted.keys() | self.excluded.keys()

    def mismatches(self, observed):
        """Mixed documents may contain useful local sections. Reject only a definite conflict."""
        bad = set()
        for kind, values in observed.items():
            if len(values) != 1:
                continue
            (value,) = values
            targets = self.wanted.get(kind)
            if value in self.excluded.get(kind, ()):
                bad.add(kind)
            elif targets and value not in targets:
                # Without an alias, a name in a different script establishes neither
                # identity nor a contradiction (for example a translated university).
                if kind in {"institution", "program"} and any(
                    value.isascii() != target.isascii() for target in targets
                ):
                    continue
                bad.add(kind)
        for (one, two), pairs in self.pairs.items():
            first, second = observed.get(one, ()), observed.get(two, ())
            if (
                len(first) == len(second) == 1
                and first <= self.wanted[one]
                and second <= self.wanted[two]
                and (next(iter(first)), next(iter(second))) not in pairs
            ):
                bad.update((one, two))
        return sorted(bad)


def resolve_scope(query, context, required, excluded, comparison):
    """Retain field boundaries and polarity instead of concatenating caller hints."""
    wanted, unwanted, conflicts, sources, pairs = {}, {}, {}, {}, {}
    fields = [("query", query), ("context", context)]
    fields.extend(("must_include", value) for value in required)
    fields.extend(("exclude_terms", value) for value in excluded)
    fields = [(name, unicodedata.normalize("NFC", text)) for name, text in fields]
    history = any(_HISTORY.search(value) for name, value in fields if name != "exclude_terms")
    admissions = any(_ADMISSIONS.search(value) for name, value in fields if name != "exclude_terms")
    origins = {}
    for name, text in fields:
        positives = []
        for kind, value, (start, _), negative in _mentions(text):
            if value is None:
                if name != "exclude_terms" and not negative:
                    conflicts[kind] = sorted(set(conflicts.get(kind, ())) | {name})
                continue
            if kind == "source_role" and not history:
                continue
            # A Korean abbreviation ending in 대 is not necessarily a university.
            # A full name or a corroborating admissions context can disambiguate it.
            if not admissions and kind in {"institution", "admission_round"}:
                standalone = re.fullmatch(re.escape(value) + _PARTICLE + "?", text.strip())
                if (
                    not standalone
                    and kind == "institution"
                    and value.endswith("대")
                    and text[start + len(value) : start + len(value) + 1] != "학"
                    and not re.search("수시|정시", text)
                ):
                    continue
                if (
                    not standalone
                    and kind == "admission_round"
                    and not _JOINT.search(text)
                    and not re.search(r"[가-힣]{2,20}대(?:\s|$)", text)
                ):
                    continue
            sources.setdefault(kind, set()).add(name)
            if name == "exclude_terms" or negative:
                unwanted.setdefault(kind, set()).add(value)
            else:
                positives.append((kind, value))
        multiple = comparison or _JOINT.search(text)
        if multiple and name != "exclude_terms":
            pairs.update(_paired_values(positives))
            for match in _PAIR.finditer(text):
                if ("version", match[1]) in positives:
                    positives.append(("version", match[2]))
        for kind, value in positives:
            previous = wanted.setdefault(kind, set())
            if previous and value not in previous and (not multiple or origins[kind] != name):
                conflicts[kind] = sorted(sources[kind])
                continue
            previous.add(value)
            origins.setdefault(kind, name)
    for kind in wanted.keys() & unwanted.keys():
        if wanted[kind].intersection(unwanted[kind]):
            conflicts[kind] = sorted(sources[kind])

    # An exact positive and negative hint for the same concept is unsatisfiable,
    # even when the concept isn't a named edition or university.
    def literal(value):
        return " ".join(value.casefold().split())

    excluded_terms = {literal(text) for name, text in fields if name == "exclude_terms"}
    opposed = {
        name for name, text in fields if name != "exclude_terms" and literal(text) in excluded_terms
    }
    if opposed and not conflicts:
        conflicts["terms"] = sorted(opposed | {"exclude_terms"})
    return ScopeRequest(wanted, unwanted, conflicts, pairs)
