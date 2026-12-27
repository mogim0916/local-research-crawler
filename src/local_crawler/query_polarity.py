"""Bounded lexical observations of topical denial, never semantic truth.

denied_spans expects NFC/casefold text. Returned offsets refer to that exact input;
normalizing source text or mapping these offsets back to source is the caller's
responsibility. A result of MAX_DENIED_SPANS entries may be incomplete: callers
must expose this conservative saturation signal instead of certifying coverage.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from functools import cached_property
import re

from .query_language import _contains, _match_spans, _matched, _normalized

MAX_CLAUSE_CHARS = 400
MAX_DENIED_SPANS = 4096
_MAX_ENGLISH_OBJECT = 160
_BREAK = re.compile(
    r"(?P<fence>`{3}|~{3})[`~]*|(?P<join>않(?:으며|고)|아니(?:며|고))\s+|"
    r"[!?\n。;,]|(?<!\d)\.|\.(?!\d)"
)
_INLINE_CODE = re.compile(r"`[^`\n]{0,398}`")
# Necessary triggers for every detailed construction below; this is deliberately
# broader than a denial match. Ordinary clauses skip masking and detailed scans.
_KOREAN_TRIGGERS = ("않", "아니", "아닌", "아닙", "없", "달리", "구별", "구분", "말고", "무관")
_ENGLISH_TRIGGERS = ("not", "never", "unlike", "rather", "instead", "distinct", "opposed", "outside", "no")
# Every detailed construction requires at least one of these literals.
_TRIGGER_LITERALS = ("않", "없", "아니라", "아닌", "다루는", "달리", "구별", "구분", "말고", "무관",
                     *_ENGLISH_TRIGGERS, "n't", "n’t")
_DENIAL_TRIGGER = re.compile(
    "|".join(_KOREAN_TRIGGERS) + r"|\b(?:" + "|".join(_ENGLISH_TRIGGERS) + r")\b|n['’]t\b"
)
_KO_ADV = r"(?:(?:전혀|일절|별로|그다지|따로|별도로|결코|아예)\s+){0,2}"
_KO_NON_COVERAGE = re.compile(
    rf"{_KO_ADV}(?:(?:다루지|설명하지|해설하지|논하지|포함하지|제공하지|언급하지)\s*않|"
    r"(?:포함되어|포함돼|적혀|남아)\s*있지\s*않)"
)
_KO_DOUBLE_NEG_TAIL = re.compile(
    r"^(?:(?:는|았|었)?다고\s+(?:볼|할|말할|단정할|보기|말하기)\s*(?:수는?\s*없|어렵|힘들)|"
    r"(?:는|았|었)?다는\s+(?:말|주장|지적|해석|판단)(?:은|는|이|가)\s*(?:사실이\s*아[니닙]|틀[리렸]|맞지\s*않|어렵)|"
    r"는\s+(?:것|건|거)(?:은|는|이|가)?\s*아[니닙])"
)
# "실려 있지 않다" can also describe cargo. Require the document location.
KO_NOT_PUBLISHED = re.compile(
    r"^\s*(?:이|본|해당)\s*(?:글|문서|자료|기사|안내|보고서|페이지)(?:에는|에서는|에)\s+"
    r"(?P<ko>[^\n.!?。]{1,160}?)\s+(?:실려|게재되어|수록되어)\s*있지\s*않(?:습니다|는다|아요|음|다)?\s*$"
)
_KO_MEANING = re.compile(r"(?:뜻하지|의미하지|가리키지)\s*않")
_KO_NOT_DOCUMENT = re.compile(r"다루는\s*(?:글|자료|문서|안내)(?:이|가)\s*(?:아니|아닙)")
_KO_ABSENCE = re.compile(
    r"(?P<noun>과제|내용|설명|안내|논의|자료)(?:은|는|이|가|도)\s*"
    r"없(?:으며|습니다|다|고|어|는|음)"
)
_KO_PIVOT = re.compile(r"(?:이|가)\s*(?:아니라|아닌)|(?:과|와)\s*(?:달리|구별|구분)|말고")
_KO_AFFIRMATIVE_CLAUSE = re.compile(
    r"(?:[가-힣](?:으며|하며|이며|루며|되며|지만)|"
    r"(?:설명|다루|소개|정리|안내|요약|제시|제공|분석|기록|수록|포함)하고|"
    r"(?:할|될|일|룰|줄|볼|쓸|을)\s+뿐(?:이며|이고|이지만)?)\s+"
)
_KO_TOPIC_WORD = re.compile(r"(?<!\w)[가-힣a-z0-9_]+\s+")
_KO_PHRASE_BREAK = re.compile(r"[^가-힣a-z0-9_ ]")
# "이름을 변경할 수 있는 조건": here -는/-은 joins a verb or adjective to the next noun and marks no topic.
_KO_ADNOMINAL = re.compile(
    r"(?:하|되|있|없|않|받|쓰|시키|만드|다루|이루|나타나|일어나|생기|남기|즐기|느끼|미치|끼치|걸리|내리|올리|"
    r"알리|열리|팔리|따르|모르|부르|오르|흐르|고르|맞추|낮추|갖추|바꾸|나누|"
    r"[가-힣][아어여려겨해]지|떨어지|이어지|나가|들어가|나오|들어오|[아어여려겨해]주|"
    r"맞|얻|읽|먹|죽|남|늘|줄|묻|듣|걷|찾|막|넣|놓|겪|돕|잡|믿|싶)는$|"
    r"^(?:보|가|오|주|지|내|사|파)는$|"
    r"(?:같|많|높|낮|좋|짧|넓|좁|깊|얕|굵|얇|젊|늙|밝|옳|싶|않|받|맞|얻|읽|찾|넣|놓|겪|잡|묻)은$|"
    r"^(?:작|적|남|살아남|막|가로막)은$"  # Whole words only: 전작은, 목적은, 전남은 and 사막은 are topics.
)
# Nouns that end like one of the verbs above.
_KO_TOPIC_NOUN = re.compile(r"^(?:지하|이하|영하|낙하|신하|부하|산하|휘하|폐하|각하|귀하|여주)는$")
_KO_WORK_TOPIC = re.compile(
    r"\s*([〈《「『])([^〈〉《》「」『』\n]{1,80})([〉》」』])(의|은|는|에서는|에서)\s+"
)
_KO_WORK_PAIR = {"〈": "〉", "《": "》", "「": "」", "『": "』"}
_DOC_NOUN = r"(?:안내|글|문서|자료|설명|장|절|수업|페이지|보고서)"
_SELF_DOC_NOUN = (
    r"(?:안내서?|글|문서|자료|설명|장|절|수업|페이지|보고서|"
    r"기사|리뷰|가이드|포스트|블로그|칼럼|강의|영상|콘텐츠|해설)"
)
_KO_SELF_DOC_SUBJECT = re.compile(
    rf"^\s*(?:이|본|해당|이번)(?:(?:\s+[가-힣a-z0-9_]{{1,20}}){{1,2}}\s+|\s*){_SELF_DOC_NOUN}(?:은|는)\s+"
)
_KO_IRRELEVANCE_ADV = r"(?:(?:전혀|아무런?|별|크게|직접적인?)\s+){0,2}"
_KO_IRRELEVANCE_BODY = re.compile(
    rf"(?:과|와)(?:는|도)?\s+{_KO_IRRELEVANCE_ADV}"
    r"(?:(?:관계(?:가|는|도)?|관련(?:이|은|도)?)\s*없(?:습니다|어요|아요|다|으며|으나|고|음)|"
    r"무관(?:합니다|해요|하다|하며|하고|함))"
    r"(?=$|[\s.,;!?。])"
)
_KO_IRRELEVANCE_DOC_END = re.compile(
    rf"(?:과|와)(?:는|도)?\s+{_KO_IRRELEVANCE_ADV}"
    rf"(?:(?:관계(?:가|는|도)?|관련(?:이|은|도)?)\s*없는|무관한)\s+{_SELF_DOC_NOUN}"
    r"(?:입니다|이다|이에요|예요|임)?(?=$|[\s.,;!?。])"
)
_KO_DOC_SUBJECT = re.compile(rf"^(?:이|본|해당|이번)?\s*{_DOC_NOUN}(?:은|는)\s*$")
_KO_LOCATION = re.compile(
    rf"(?:이|본|해당|이번)?\s*{_DOC_NOUN}(?:안|내)?(?:에서는|에서|에는|에)\s*$"
)
_EN_NON_COVERAGE = re.compile(
    r"\b(?:(?:does\s+not|doesn['’]t|do\s+not|don['’]t|will\s+not|won['’]t|never)\s+"
    r"(?:cover|discuss|explain|address|include|describe|teach|mean|refer\s+to)|"
    r"not\s+about|outside\s+(?:the\s+)?scope\s+of|"
    r"no\s+(?:discussion|coverage|explanation)\s+of)\b"
)
_EN_CONTRAST = re.compile(
    r"\b(?:not\s+(?:a|an|the)|unlike|rather\s+than|instead\s+of|"
    r"distinct\s+from|as\s+opposed\s+to)\s+"
)
_EN_STOP = re.compile(
    r"\b(?:but|however|whereas|although|yet|instead|rather|"
    r"is|are|was|were)\b|\b(?:which|that)\s+(?:is|are|was|were)\b|"
    r"\band\s+(?:does|will|is|are|covers|explains|discusses)\b"
)


def _bounded(text: str, start: int, end: int) -> Iterator[tuple[int, str]]:
    """Materialize only small chunks, including for delimiter-free documents."""
    while start < end:
        stop = min(start + MAX_CLAUSE_CHARS, end)
        if stop < end:
            space = text.rfind(" ", start + MAX_CLAUSE_CHARS // 2, stop)
            if space != -1:
                stop = space + 1
        yield start, text[start:stop]
        start = stop


def _clauses(text: str) -> Iterator[tuple[int, str]]:
    start = 0
    fence = ""
    for match in _BREAK.finditer(text):
        marker = match.group("fence")
        if marker:
            if not fence:
                yield from _bounded(text, start, match.start())
                fence = marker[0]
            elif marker[0] == fence:
                fence = ""
            start = match.end()
        elif not fence:
            stop = match.end() if match.group("join") else match.start()
            yield from _bounded(text, start, stop)
            start = match.end()
    if not fence:
        yield from _bounded(text, start, len(text))


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and (text[start].isspace() or text[start] in "\"'([{“‘"):
        start += 1
    while end > start and (text[end - 1].isspace() or text[end - 1] in "\"')]}”’"):
        end -= 1
    return start, end


def _ko_topic(text: str) -> tuple[str, int] | None:
    """The first noun phrase marked as a topic with 은/는, and where the text after it starts.

    A word that only modifies the next noun is passed over, as is one whose own object (을/를)
    came just before it.
    """
    has_object = False
    for match in _KO_TOPIC_WORD.finditer(text):
        word = match.group().rstrip()
        if len(word) < 2 or word[-1] not in "은는":
            has_object = has_object or (len(word) > 1 and word[-1] in "을를")
            continue
        if has_object or (_KO_ADNOMINAL.search(word) and not _KO_TOPIC_NOUN.search(word)):
            has_object = False
            continue
        start = max(0, match.end() - 82)
        for stop in _KO_PHRASE_BREAK.finditer(text, start, match.start()):
            start = stop.end()
        return text[start:match.end()].lstrip(), match.end()
    return None


def _ko_object(text: str, end: int, *, sense: bool, after: str = "") -> tuple[int, int]:
    start = 0
    # A second comparison must not swallow the affirmative side of the first.
    for previous in _KO_PIVOT.finditer(text, 0, end):
        start = previous.end()
    if not sense:
        for clause_end in _KO_AFFIRMATIVE_CLAUSE.finditer(text, start, end):
            start = clause_end.end()
        if (self_doc := _KO_SELF_DOC_SUBJECT.match(text, start, end)) and text[self_doc.end():end].strip():
            start = self_doc.end()
    prefix = text[start:end]
    if topic := _ko_topic(prefix):
        phrase, topic_end = topic
        tail = prefix[topic_end:].strip()
        if tail and (sense or _KO_DOC_SUBJECT.search(phrase)
                     or re.search(r"[을를은는이가도]$", tail)):
            start += topic_end
    if sense and (work_topic := _KO_WORK_TOPIC.match(text, start, end)):
        tail = text[work_topic.end():end].strip()
        # Keep the title denied if brackets mismatch or if the exact noun repeats
        # after the contrast across the same clause or following clauses in the paragraph.
        trailing = text[end:] + after
        if (tail and _KO_WORK_PAIR.get(work_topic[1]) == work_topic[3]
                and tail not in trailing):
            start = work_topic.end()
    location = _KO_LOCATION.search(text, start, end)
    if location:
        end = location.start()
    return _trim(text, start, end)


def _english_object(text: str, start: int, maximum: int) -> tuple[int, int]:
    end = min(len(text), start + maximum)
    stop = _EN_STOP.search(text, start, end)
    if stop:
        if stop.group() in {"is", "are", "was", "were"}:
            # Without punctuation, the intervening subject is ambiguous:
            # 'unlike x concept y is ...'. Omit rather than deny that subject.
            return start, start
        end = stop.start()
    # A cap must not turn the first half of a word into denied evidence.
    if end < len(text) and end > start and text[end - 1].isalnum() and text[end].isalnum():
        space = text.rfind(" ", start, end)
        end = space if space != -1 else start
    return _trim(text, start, end)


def denied_spans(normalized_text: str) -> list[tuple[int, int, str]]:
    """Return up to 4096 (start, end, kind) observations in input coordinates.

    Kinds are ``non_coverage`` and ``sense_negation``. Ordinary fact negation
    (``does not stack``, ``하지 않습니다``) has no broad negation window.
    Only explicit lexical constructions are observed; omitted constructions,
    long split clauses, quotations, and negation of a negation remain uncertain.
    Fenced and single-backtick code is ignored. A saturated result is incomplete
    or potentially incomplete; callers can detect it with ``len(result)``.
    """
    # Long ordinary text can skip clause splitting. Use literal containment
    # because a clause or chunk boundary can create a regex word boundary.
    if len(normalized_text) >= MAX_CLAUSE_CHARS and not any(
        literal in normalized_text for literal in _TRIGGER_LITERALS
    ):
        return []
    result: list[tuple[int, int, str]] = []
    prev_end = 0
    sentence_has_self_doc = False
    for offset, original in _clauses(normalized_text):
        same_sentence = offset > prev_end and normalized_text[prev_end:offset].strip() == ","
        prev_end = offset + len(original)
        if not same_sentence:
            sentence_has_self_doc = bool(_KO_SELF_DOC_SUBJECT.match(original))
        clause_has_self_doc = bool(_KO_SELF_DOC_SUBJECT.match(original)) if same_sentence else sentence_has_self_doc
        if not _DENIAL_TRIGGER.search(original):
            continue
        text = _INLINE_CODE.sub(lambda match: " " * len(match.group()), original)
        local: set[tuple[int, int, str]] = set()
        clause_end = offset + len(original)
        para_break = normalized_text.find("\n\n", clause_end, min(len(normalized_text), clause_end + 400))
        after_end = para_break if para_break != -1 else min(len(normalized_text), clause_end + 400)
        after = normalized_text[clause_end:after_end]
        for pattern, kind in (
            (_KO_NON_COVERAGE, "non_coverage"),
            (_KO_MEANING, "sense_negation"),
            (_KO_NOT_DOCUMENT, "non_coverage"),
        ):
            for match in pattern.finditer(text):
                if kind == "non_coverage" and pattern is _KO_NON_COVERAGE and _KO_DOUBLE_NEG_TAIL.match(text[match.end():]):
                    continue
                if len(text) - match.end() <= 50:
                    left, right = _ko_object(text, match.start(), sense=kind == "sense_negation", after=after)
                    if left < right:
                        local.add((left, right, kind))
        if match := KO_NOT_PUBLISHED.fullmatch(text):
            local.add((*match.span("ko"), "non_coverage"))
        if clause_has_self_doc or sentence_has_self_doc:
            for match in _KO_IRRELEVANCE_BODY.finditer(text):
                if len(text) - match.end() <= 50:
                    if not clause_has_self_doc and _ko_topic(text[:match.start()]):
                        continue
                    left, right = _ko_object(text, match.start(), sense=False, after=after)
                    if left < right:
                        local.add((left, right, "non_coverage"))
        for match in _KO_IRRELEVANCE_DOC_END.finditer(text):
            if len(text) - match.end() <= 50:
                left, right = _ko_object(text, match.start(), sense=False, after=after)
                if left < right:
                    local.add((left, right, "non_coverage"))
        for match in _KO_ABSENCE.finditer(text):
            if len(text) - match.end() <= 50:
                left, right = _ko_object(text, match.end("noun"), sense=False, after=after)
                if left < right:
                    local.add((left, right, "non_coverage"))
        for match in _KO_PIVOT.finditer(text):
            if match.group() == "말고" and text[:match.start()].rstrip().endswith("지"):
                continue
            left, right = _ko_object(text, match.start(), sense=True, after=after)
            if left < right:
                local.add((left, right, "sense_negation"))
        for pattern, kind, maximum in (
            (_EN_NON_COVERAGE, "non_coverage", _MAX_ENGLISH_OBJECT),
            (_EN_CONTRAST, "sense_negation", 100),
        ):
            for match in pattern.finditer(text):
                left, right = _english_object(text, match.end(), maximum)
                if left < right:
                    local.add((left, right, kind))
        for left, right, kind in sorted(local):
            result.append((offset + left, offset + right, kind))
            if len(result) == MAX_DENIED_SPANS:
                return result
    return result


_HEADING_LINE_RE = re.compile(r"(?m)^ {0,3}\#{1,6}[^\n]*")
_DOCUMENT_NON_COVERAGE = re.compile(
    r"(?m)(?:^|(?<=[.!?。]))[^\S\n]*"
    r"(?:this[ \t]+(?:article|document|guide|page|report|paper)[ \t]+"
    r"(?:does[ \t]+not|doesn['’]t|will[ \t]+not)[ \t]+"
    r"(?:cover|discuss|explain|address|include|describe|teach)\b[ \t]+(?P<en>[^\n.!?。]{1,160})|"
    r"(?:이|본|해당)(?:(?:[ \t]+[가-힣a-z0-9_]{1,20}){1,2}[ \t]+|[ \t]*)"
    r"(?:안내서?|글|문서|자료|설명|장|절|수업|페이지|보고서|기사|리뷰|가이드|포스트|블로그|칼럼|강의|영상|콘텐츠|해설)"
    r"(?:에서는|은|는)[ \t]+(?P<ko>[^\n.!?。]{1,160}?)"
    r"(?:[ \t]+(?:(?:전혀|일절|별로|그다지|따로|별도로|결코|아예)[ \t]+){0,2}"
    r"(?:다루지|설명하지|해설하지|논하지|포함하지|제공하지|언급하지)[ \t]+않"
    r"(?!(?:(?:는|았|었)?다고[ \t]+(?:볼|할|말할|단정할|보기|말하기)[ \t]*(?:수는?[ \t]*없|어렵|힘들)|"
    r"(?:는|았|었)?다는[ \t]+(?:말|주장|지적|해석|판단)(?:은|는|이|가)[ \t]*(?:사실이[ \t]*아[니닙]|틀[리렸]|맞지[ \t]*않|어렵)|"
    r"는[ \t]+(?:것|건|거)(?:은|는|이|가)?[ \t]*아[니닙]))|"
    r"(?:과|와)(?:는|도)?[ \t]+(?:(?:전혀|아무런?|별|크게|직접적인?)[ \t]+){0,2}"
    r"(?:(?:관계(?:가|는|도)?|관련(?:이|은|도)?)[ \t]*없(?:습니다|어요|아요|다|으며|으나|고|음)|"
    r"무관(?:합니다|해요|하다|하며|하고|함))(?=$|[\s.,;!?。])))"
)


class PolarityIndex:
    """Normalized text with bounded denial and heading coordinates for lexical matching."""

    def __init__(self, text, *, heading_lines=None, _observations=None):
        self.normalized = _normalized(text)
        self._heading_lines = heading_lines
        observations = denied_spans(self.normalized) if _observations is None else _observations
        self.ranges = []
        self.non_coverage_ranges = []
        self.sense_negation_ranges = []
        for left, right, kind in observations:
            target = self.non_coverage_ranges if kind == "non_coverage" else self.sense_negation_ranges
            for ranges in (self.ranges, target):
                if ranges and left <= ranges[-1][1]:
                    ranges[-1] = (ranges[-1][0], max(right, ranges[-1][1]))
                else:
                    ranges.append((left, right))
        self._ends = [right for _, right in self.ranges]
        self.observation_count = len(observations)

    @cached_property
    def headings(self):
        if self._heading_lines is None:
            return [match.span() for match in _HEADING_LINE_RE.finditer(self.normalized)]
        offset, headings = 0, []
        for number, visible in enumerate(self.normalized.split("\n")):
            if number in self._heading_lines:
                headings.append((offset, offset + len(visible)))
            offset += len(visible) + 1
        return headings

    @cached_property
    def _heading_starts(self):
        return [left for left, _ in self.headings]

    def denied(self, start, end):
        index = bisect_right(self._ends, start)
        return index < len(self.ranges) and self.ranges[index][0] < end

    def heading(self, start, end):
        index = bisect_left(self._heading_starts, end) - 1
        return index >= 0 and self.headings[index][1] > start

    @cached_property
    def positive(self):
        if not self.ranges:
            return self.normalized
        fragments, cursor = [], 0
        for left, right in self.ranges:
            fragments.extend((self.normalized[cursor:left], " " * (right - left)))
            cursor = right
        fragments.append(self.normalized[cursor:])
        return "".join(fragments)

    @cached_property
    def prose_positive(self):
        if not self.headings:
            return self.positive
        return _HEADING_LINE_RE.sub(lambda match: " " * len(match.group()), self.positive)

    @cached_property
    def denied_text(self):
        return "\n\x00\n".join(self.normalized[left:right] for left, right in self.ranges)

    def __getitem__(self, name):
        return getattr(self, name)


def _support(view, terms, plan):
    if not view.ranges:
        return _matched(view.normalized, terms, plan, normalized=True), []
    positive, denied_only = [], []
    for term in terms:
        spans = _match_spans(view.normalized, term, plan, normalized=True)
        affirmative = [span for span in spans if not view.denied(*span)]
        # A homonym heading alone cannot cancel a prose topic denial.
        if any(not view.heading(*span) for span in affirmative):
            positive.append(term)
        elif _contains(view.denied_text, term, plan, normalized=True):
            # A capped positional sample must not hide a later affirmative
            # definition after many denials or repeated headings.
            if _contains(view.prose_positive, term, plan, normalized=True):
                positive.append(term)
            else:
                denied_only.append(term)
        elif affirmative:
            positive.append(term)
    return positive, denied_only


def _index(text):
    return text if isinstance(text, PolarityIndex) else PolarityIndex(text)


def positive_index_text(text, plan, *, view=None):
    """Same-length NFC view for scoring; not a source replacement."""
    if plan.comparison_requested:
        if view is not None:
            return view.normalized
        return text.normalized if isinstance(text, PolarityIndex) else _normalized(text)
    return (view if view is not None else _index(text))["positive"]


def matched_query_terms(text, plan, terms=None, *, view=None):
    """Original concept labels supported outside topical-denial-only text."""
    terms = plan.core_terms if terms is None else terms
    if plan.comparison_requested:
        if view is not None:
            return _matched(view.normalized, terms, plan, normalized=True)
        if isinstance(text, PolarityIndex):
            return _matched(text.normalized, terms, plan, normalized=True)
        return _matched(text, terms, plan)
    return _support(view if view is not None else _index(text), terms, plan)[0]
