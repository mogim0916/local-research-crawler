"""Deterministic lexical intent alignment, never semantic truth verification.

No network, model, topic blacklist or preferred-site list is used. Contrastive
mentions are local lexical heuristics, not a linguistic safety guarantee.
"""

from dataclasses import dataclass, field
from bisect import bisect_left, bisect_right
from collections import Counter
from functools import cached_property, lru_cache
import copy
from itertools import islice
import math
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .korean_match import auxiliary_terms, compiled_aux_pattern, _source_ranges
from .query_language import query_tokens, quoted_literals, is_request_word, literal_variants
from .query_polarity import denied_spans, MAX_DENIED_SPANS

ENTITY_TYPES = frozenset(("any", "film_tv", "game", "book_comics", "music", "art_heritage",
                          "place", "person_org", "concept_event"))
_GRAMMAR = frozenset(("에", "의", "에서", "관련", "대한", "무엇", "알려줘", "설명", "뜻",
    "어떻게", "어떤", "있는", "하는", "해주세요", "대해", "및", "그리고", "the", "a", "an", "and", "or", "of",
    "to", "for", "in", "on", "what", "how", "is", "are", "please", "about", "explain")) | frozenset(
    "from with by at as was were be been being do does did which who when where can could would should "
    "i we you your my our me it its this that these those have has had will may into through than then "
    "there specific particular use choose".split())
_DEFINITION_MARKERS = frozenset(("뜻", "의미", "무엇", "설명", "알려줘", "뭐"))
_TOKEN = re.compile(r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*|\d[\d,]*(?:\.\d+)?(?:[MmKk])?|[^\W_]+")
_SHORT_HANGUL = re.compile(r"[가-힣]{1,2}\Z")
_SHORT_HANGUL_2 = re.compile(r"[가-힣]{2}")
_HANGUL_2_80_RE = re.compile(r"[가-힣]{2,80}")
_CONTRACTION_RE = re.compile(r"\b[A-Za-z]+n['’]t\b")
_HAS_ASCII_ALNUM_RE = re.compile(r"[a-z0-9]")
_HAS_HANGUL_RE = re.compile(r"[가-힣]")
_COMPARISON_RE = re.compile(r"비교|차이|구별|대조|다른\s*점|\b(?:compare|comparison|differences?|versus|vs)\b")
_HEADING_LINE_RE = re.compile(r"(?m)^ {0,3}\#{1,6}[^\n]*")
# Conservative evidence strength only, not morphological rewriting. In
# particular 인/적/장/화 are not endings here: 사회인/사회적/운동장/운동화
# must remain discoverable without certifying 사회/운동 as whole concepts.
_SOURCE_PARTICLES = (r"(?:들)?(?:으로부터|로부터|에게서|한테서|으로서|으로써|로서|로써|"
    r"께서|께|에게|한테|에서|에선|까지|부터|보다|처럼|으로|로|에|을|를|이|가|와|과|랑|의)?"
    r"(?:은|는|도|만|부터|까지|조차|마저|라도){0,2}(?:의)?")
_SOURCE_PREDICATES = (r"이라는|이란|라는|란|이다|입니다|이었다|였다|이고|이며|이지만|이라고|이라면|"
    r"이나|이든|인지|인가|하다|한다|하는|하며|하고|하지만|해서|했다|해요|하세요")
_RIGHT_END = rf"(?=$|[^\w]|(?:{_SOURCE_PARTICLES}|{_SOURCE_PREDICATES})(?!\w))"
_SCHEMA_TYPES = {
    "movie": "film_tv", "tvseries": "film_tv", "tvepisode": "film_tv", "video.movie": "film_tv",
    "videogame": "game", "videogameseries": "game", "book": "book_comics", "comicseries": "book_comics",
    "comicstory": "book_comics", "musicgroup": "music", "musicalbum": "music", "musicrecording": "music",
    "musiccomposition": "music", "visualartwork": "art_heritage", "painting": "art_heritage",
    "sculpture": "art_heritage", "place": "place", "localbusiness": "place", "touristattraction": "place",
    "person": "person_org", "organization": "person_org", "event": "concept_event", "definedterm": "concept_event",
    "museum": "art_heritage", "artgallery": "art_heritage", "exhibitionevent": "art_heritage",
    "exhibition": "art_heritage", "photograph": "art_heritage", "game": "game", "movieseries": "film_tv",
    "tvseason": "film_tv", "comicissue": "book_comics", "bookseries": "book_comics",
    "musicrelease": "music", "musicplaylist": "music", "performinggroup": "music",
    "music.album": "music", "music.song": "music", "music.musician": "music", "music.playlist": "music",
    "video.tv_show": "film_tv", "video.episode": "film_tv", "met.collection_record": "art_heritage"}


def _normalized(value):
    return unicodedata.normalize("NFC", value).casefold()


def _validated(value, name, maximum, *, query_whitespace=False):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum or len(value) > maximum
            or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"}
                   and not (query_whitespace and char in "\r\n\t") for char in value)):
        raise ValueError(f"{name} must contain 1..{maximum} characters without control characters.")
    return value


def _hints(value, name, maximum):
    if value is None:
        return ()
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{name} must contain 1..{maximum} strings.")
    return tuple(dict.fromkeys(_validated(item, name, 80).strip() for item in value))


def _tokens(value):
    return query_tokens(value)


def _is_definition_token(value, *, preserve=()):
    return value not in preserve and (value == "정의" or "정의" in literal_variants(value)[1:])


def _core(tokens, maximum, *, preserve=()):
    normalized_tokens = []
    for value in tokens:
        if not isinstance(value, str):
            raise ValueError("tokens must contain strings.")
        normalized_tokens.append(_normalized(value).strip())
    candidates = []
    for value in normalized_tokens:
        functional = (value in _GRAMMAR or is_request_word(value)
                      or any(form in _GRAMMAR or is_request_word(form) for form in literal_variants(value)[1:]))
        if not value or functional and value not in preserve or len(value) > 80:
            continue
        candidates.append(value)
    other_content = any(not _is_definition_token(value, preserve=preserve) for value in candidates)
    has_marker = any(
        is_request_word(tok) or any(form in _DEFINITION_MARKERS for form in literal_variants(tok))
        for tok in normalized_tokens if tok
    )
    result, seen = [], set()
    for index, value in enumerate(candidates):
        if _is_definition_token(value, preserve=preserve) and other_content:
            if has_marker or (index == len(candidates) - 1 and index >= 2 and candidates[index - 1].endswith("의")):
                continue
        key = "1000000" if value in {"1m", "1,000,000", "1000000"} else value
        if key not in seen:
            result.append(value)
            seen.add(key)
        if len(result) >= maximum:
            break
    return tuple(result)


def _alias_forms(raw, *, short=False, protected=False):
    forms = list(literal_variants(raw, protected=protected))
    # A one-syllable stem is allowed only in an adjacent multiword Hangul
    # phrase, e.g. 엘든 링의. Bare names keep the conservative language rules.
    term = _normalized(raw)
    if not protected and short and _SHORT_HANGUL_2.fullmatch(term) and term[-1] in "의은는":
        forms.append(term[:-1])
    return tuple(dict.fromkeys(forms))


def _alias_table(sources):
    rows = {}
    for source in sources:
        source = unicodedata.normalize("NFC", source)
        raw_words = list(islice(_TOKEN.finditer(source), 128))
        raw_by_token = {token: match.group() for match in raw_words for token in query_tokens(match.group())}
        explicit = {token for literal in quoted_literals(source) for token in query_tokens(literal)}
        words = query_tokens(source)
        for index, term in enumerate(words):
            raw = raw_by_token.get(term, term)
            short = index > 0 and bool(_HANGUL_2_80_RE.fullmatch(words[index - 1]))
            rows.setdefault(term, _alias_forms(raw, short=short, protected=term in explicit))
        if "not" in words:
            for match in islice(_CONTRACTION_RE.finditer(source), 8):
                original = match.group().casefold()
                rows["not"] = tuple(dict.fromkeys((*rows.get("not", ("not",)),
                    original.replace("’", "'"), original.replace("'", "’"))))
    return tuple(rows.items())


@dataclass(frozen=True)
class QueryPlan:
    raw_query: str
    core_terms: tuple[str, ...]
    core_phrases: tuple[str, ...]
    context_terms: tuple[str, ...]
    must_include: tuple[str, ...]
    exclude_terms: tuple[str, ...]
    entity_type: str
    clarity: str
    provider_query: str
    _term_aliases: tuple = field(default=(), repr=False)
    profile_aliases: tuple = field(default=(), repr=False)
    provider_query_whitespace_folded: bool = False
    provider_query_too_long: bool = False

    def as_dict(self):
        return {"raw_query": self.raw_query, "core_terms": list(self.core_terms),
            "core_phrases": list(self.core_phrases), "context_terms": list(self.context_terms),
            "must_include": list(self.must_include), "exclude_terms": list(self.exclude_terms),
            "entity_type": self.entity_type, "clarity": self.clarity, "provider_query": self.provider_query,
            "provider_query_whitespace_folded": self.provider_query_whitespace_folded,
            "provider_query_too_long": self.provider_query_too_long,
            **({"profile_aliases": {term: list(values) for term, values in self.profile_aliases}}
               if self.profile_aliases else {})}


def build_query_plan(query, *, context=None, must_include=None, exclude_terms=None,
                     entity_type="any", scoped=False, tokens=None, aliases=None) -> QueryPlan:
    """Plan raw independent concepts; compatibility ``tokens`` adds no concepts.

    ``aliases`` is a caller-owned profile contract, not an inferred ontology.
    Matching inflections and aliases never change the query or source text.
    """
    query = _validated(query, "query", 2000, query_whitespace=True)
    if context is not None:
        context = _validated(context, "context", 200)
    if not isinstance(entity_type, str) or entity_type not in ENTITY_TYPES:
        raise ValueError("entity_type is not supported.")
    if type(scoped) is not bool:
        raise ValueError("scoped must be a boolean.")
    if tokens is not None and not isinstance(tokens, (list, tuple, set, frozenset)):
        raise ValueError("tokens must be a bounded sequence of strings.")
    if tokens is not None and any(not isinstance(item, str) for item in islice(tokens, 128)):
        raise ValueError("tokens must contain strings.")
    # Compatibility-only argument: ranker expansions are not independent ideas.
    base = _tokens(query)[:128]
    quoted = quoted_literals(query)
    explicit_tokens = {term for phrase in quoted for term in _tokens(phrase)}
    core = _core(base, 32, preserve=explicit_tokens)
    if not core and base:
        # Standalone grammar words can also be exact programming identifiers.
        non_request = tuple(dict.fromkeys(_normalized(term).strip() for term in base
                                          if isinstance(term, str) and 0 < len(term.strip()) <= 80
                                          and not is_request_word(term)))[:32]
        core = non_request or tuple(dict.fromkeys(_normalized(term).strip() for term in base
                                                if isinstance(term, str) and 0 < len(term.strip()) <= 80))[:32]
    context_core = _core(_tokens(context or ""), 8)
    must, exclude = _hints(must_include, "must_include", 6), _hints(exclude_terms, "exclude_terms", 8)
    raw_core = [token for token in _tokens(query) if token in core]
    phrases = tuple(dict.fromkeys([*quoted, *(" ".join(pair) for pair in zip(raw_core, raw_core[1:]))]))[:8]
    explicit = bool(context or must or exclude or entity_type != "any" or scoped or quoted)
    clarity = "explicit" if explicit else "multi_term" if len(core) >= 2 else "ambiguous_bare"
    provider = " ".join(query.split())
    whitespace_folded = provider != query
    if len(core) == 1 and (context_core or must):
        additions = [term for term in (*context_core, *_core(_tokens(" ".join(must)), 8)) if not _contains(provider, term)]
        for term in list(dict.fromkeys(additions))[:2]:
            provider += " " + term
    term_aliases = dict(_alias_table((query, context or "", *must, *exclude)))
    profile = []
    if aliases is not None:
        if not isinstance(aliases, dict) or len(aliases) > 8:
            raise ValueError("aliases must be a dictionary of at most 8 concepts.")
        for term, values in aliases.items():
            term = _normalized(_validated(term, "alias concept", 80))
            if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 4:
                raise ValueError("Each alias concept must have 1..4 literal aliases.")
            values = tuple(dict.fromkeys(_normalized(_validated(value, "literal alias", 80)) for value in values))
            term_aliases[term] = tuple(dict.fromkeys((*term_aliases.get(term, (term,)), *values)))
            profile.append((term, values))
    # Profile aliases chain through the same single-concept inflection forms.
    if profile:
        for concept in dict.fromkeys((*core, *context_core, *must, *exclude)):
            forms = term_aliases.get(concept, (concept,))
            expanded = [alias for key, values in profile if key in forms for alias in values]
            if expanded:
                term_aliases[concept] = tuple(dict.fromkeys((*forms, *expanded)))
    return QueryPlan(query, core, phrases, context_core, must, exclude, entity_type, clarity, provider,
        tuple(term_aliases.items()), tuple(profile), whitespace_folded, len(provider) > 500)


@lru_cache(maxsize=256)
def _alias_map(term_aliases: tuple) -> dict[str, tuple[str, ...]]:
    return dict(term_aliases)


@lru_cache(maxsize=1024)
def _pattern(term):
    term = _normalized(term)
    if term in {"1m", "1000000", "1,000,000", "1 million"}:
        return r"(?<!\w)(?:1m|1000000|1,000,000|1\s+million)(?!\w)"
    pattern = r"[ \t]{0,4}".join(re.escape(part) for part in term.split())
    if _HAS_ASCII_ALNUM_RE.search(term) and not _HAS_HANGUL_RE.search(term):
        pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
    return pattern


@lru_cache(maxsize=1024)
def _compiled_pattern(term):
    return re.compile(_pattern(term))


@lru_cache(maxsize=1024)
def _compiled_right_pattern(pattern):
    return re.compile("(?:" + pattern + ")" + _RIGHT_END)


@lru_cache(maxsize=512)
def _compiled_phrase_pattern(forms_tuple, has_hangul):
    options = ["(?:" + "|".join(re.escape(form) for form in forms) + ")" for forms in forms_tuple]
    pattern = r"[ \t]{0,4}".join(options)
    if not has_hangul:
        pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
    return re.compile(pattern)


def _forms(term, plan):
    norm = _normalized(term)
    return _alias_map(plan._term_aliases).get(norm, (norm,)) if plan else (norm,)


def _match_spans(text, term, plan=None, *, limit=32, normalized=False):
    """Shared bounded positions in NFC/casefold text; never source offsets."""
    normalized_text, found = text if normalized else _normalized(text), set()
    parts = term.split()
    if len(parts) > 1:
        compiled = _compiled_phrase_pattern(
            tuple(_forms(part, plan) for part in parts),
            bool(_HAS_HANGUL_RE.search(term)),
        )
        found.update((match.start(), match.end()) for match in islice(compiled.finditer(normalized_text), limit))
    for form in _forms(term, plan):
        found.update((match.start(), match.end()) for match in islice(_compiled_pattern(form).finditer(normalized_text), limit))
        for auxiliary in auxiliary_terms(form):
            if "".join(auxiliary.literal.split()) != "".join(form.split()):
                continue
            found.update((match.start(), match.end()) for match in islice(
                compiled_aux_pattern(auxiliary.pattern).finditer(normalized_text), limit))
    return sorted(found)[:limit]


def _contains(text, term, plan=None, *, normalized=False):
    return bool(_match_spans(text, term, plan, limit=1, normalized=normalized))


def _matched(text, terms, plan=None, *, normalized=False):
    if not normalized:
        text = _normalized(text)
    return [term for term in terms if _match_spans(text, term, plan, limit=1, normalized=True)]


def _right_bounded_match(text, term, plan):
    patterns = [_pattern(form) for form in _forms(term, plan)]
    parts = term.split()
    if len(parts) > 1:
        patterns.append(r"[ \t]{0,4}".join("(?:" + "|".join(re.escape(form) for form in _forms(part, plan)) + ")" for part in parts))
    for form in _forms(term, plan):
        patterns.extend(aux.pattern for aux in auxiliary_terms(form)
            if "".join(aux.literal.split()) == "".join(form.split()))
    return any(_compiled_right_pattern(pattern).search(text) for pattern in dict.fromkeys(patterns))


# Continuations that keep a short Korean term as the same word in any field: light-verb
# conjugations of a verbal noun (촬영했습니다, 포함되지, 정리해, 축조된, 허용됩니다), the
# copula (단신이었나, 키였다는) and the particle 나 (객체나, 통계나). One-syllable derivational
# endings (사회적, 사회인, 운동장, 곡성군, 논술형) and noun compounds (산출세액) still change or
# narrow the concept, so those matches stay weak.
_LIGHT_VERB_START = r"(?:하|해|했|한|할|함|합|되|돼|됐|된|될|됨|됩|시키|시켜|시켰|시킨|시킬|당하|당해|당했|당한)"
_COPULA_START = r"(?:이었|였|이에요|예요|입니|이라|이란|이며|이고|이지|이던|인지|인가)"


@lru_cache(maxsize=512)
def _compiled_stem_pattern(pattern, two_syllables):
    tails = [_COPULA_START] + ([_LIGHT_VERB_START, r"나(?![가-힣])"] if two_syllables else [])
    return re.compile("(?<![가-힣])(?:" + pattern + ")(?:" + "|".join(tails) + ")")


def _inflected_stem_match(text, term, plan):
    """The term is the stem of an inflected word, not the first part of another word."""
    for form in _forms(term, plan):
        if _SHORT_HANGUL.fullmatch(form) and _compiled_stem_pattern(_pattern(form), len(form) == 2).search(text):
            return True
    return False


def _weak_short_terms(text, terms, plan, *, normalized=False):
    """Short prefix-only matches keep recall but cannot certify topic support."""
    short = [term for term in terms if any(_SHORT_HANGUL.fullmatch(form) for form in _forms(term, plan))]
    if not short:
        return []
    if not normalized:
        text = _normalized(text)
    weak = [term for term in short if _match_spans(text, term, plan, limit=1, normalized=True)
            and not _right_bounded_match(text, term, plan) and not _inflected_stem_match(text, term, plan)]
    if not weak:
        return []
    # A prefix match reads as the same concept when every other query term (two or more)
    # stands as its own word in the same text: 정시모집 입시결과 for 정시 입시결과, 결승전 진출
    # 국가 for 결승 진출 국가. With one other term (산출세액 … 근거) it stays weak.
    others = [core for core in plan.core_terms if core not in weak]
    if len(others) >= 2 and all(_right_bounded_match(text, core, plan) or _inflected_stem_match(text, core, plan)
                                for core in others):
        return []
    # Exact compact multi-concept phrases (사회운동, 엘든링, 등운동) retain
    # strength. A different matched pair cannot excuse an unrelated prefix.
    whole = " ".join(plan.core_terms)
    context_phrases = [" ".join(plan.context_terms), *plan.must_include]
    context_phrases.extend(" ".join(pair) for pair in zip(plan.context_terms, plan.context_terms[1:]))
    for term in weak:
        for core in plan.core_terms[:8]:
            if core != term:
                context_phrases.extend((term + " " + core, core + " " + term))
    for phrase in dict.fromkeys([whole, *plan.core_phrases, *context_phrases]):
        if len(_tokens(phrase)) < 2:
            continue
        contained = [term for term in weak if _contains(phrase, term, plan)]
        if contained and _right_bounded_match(text, phrase, plan):
            weak = [term for term in weak if term not in contained]
        if not weak:
            break
    return weak


@lru_cache(maxsize=256)
def _comparison_query(plan):
    return bool(_COMPARISON_RE.search(_normalized(plan.raw_query)))


class PreparedText:
    """Request-local normalized index with sparse denial/heading coordinates.

    No global text cache and no replacement of the preserved source. Positive
    masking is lazy; support checks need neither a prose nor a denied copy.
    """
    def __init__(self, text):
        self.normalized = _normalized(text)
        observations = denied_spans(self.normalized)
        self.ranges = []
        for left, right, _ in observations:
            if self.ranges and left <= self.ranges[-1][1]:
                self.ranges[-1] = (self.ranges[-1][0], max(right, self.ranges[-1][1]))
            else:
                self.ranges.append((left, right))
        self._ends = [right for _, right in self.ranges]
        self.headings = [(match.start(), match.end()) for match in _HEADING_LINE_RE.finditer(self.normalized)]
        self._heading_starts = [left for left, _ in self.headings]
        self.complete = len(observations) < MAX_DENIED_SPANS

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


def _polarity_view(text):
    return text if isinstance(text, PreparedText) else PreparedText(text)


def _support(view, terms, plan):
    positive, denied_only = [], []
    for term in terms:
        spans = _match_spans(view.normalized, term, plan, normalized=True)
        affirmative = [span for span in spans if not view.denied(*span)]
        # A homonym heading alone cannot cancel a prose topic denial.
        if any(not view.heading(*span) for span in affirmative):
            positive.append(term)
        elif view.ranges and _match_spans(view.denied_text, term, plan, limit=1, normalized=True):
            # A capped positional sample must not hide a later affirmative
            # definition after many denials or repeated headings.
            if _match_spans(view.prose_positive, term, plan, limit=1, normalized=True):
                positive.append(term)
            else:
                denied_only.append(term)
        elif affirmative:
            positive.append(term)
    return positive, denied_only


def positive_index_text(text, plan, *, view=None):
    """Same-length NFC view for scoring; not a source replacement."""
    if _comparison_query(plan):
        if view is not None:
            return view.normalized
        return text.normalized if isinstance(text, PreparedText) else _normalized(text)
    return (view if view is not None else _polarity_view(text))["positive"]


def matched_query_terms(text, plan, terms=None, *, view=None):
    """Original concept labels supported outside topical-denial-only text."""
    terms = plan.core_terms if terms is None else terms
    if _comparison_query(plan):
        if view is not None:
            return _matched(view.normalized, terms, plan, normalized=True)
        if isinstance(text, PreparedText):
            return _matched(text.normalized, terms, plan, normalized=True)
        return _matched(text, terms, plan)
    return _support(view if view is not None else _polarity_view(text), terms, plan)[0]


def first_query_match_position(text, plan, terms=None):
    """Original source offset of positive evidence, including NFC/NFD maps."""
    indexed = positive_index_text(text, plan)
    spans = [span for term in (plan.core_terms if terms is None else terms)
             for span in _match_spans(indexed, term, plan, limit=1, normalized=True)]
    return _source_ranges(text, [min(spans)])[0][0] if spans else None


def _quorum(size):
    return min(2, size)


def _enough(matched, plan):
    # Minimum positive lexical evidence, never an arbitrary first-word gate.
    return len(matched) >= _quorum(len(plan.core_terms)) and (
        len(plan.core_terms) < 3 or any(char.isalpha() for term in matched for char in term))


def _phrase(text, plan, *, weak_terms=None, normalized=False):
    if not normalized:
        text = _normalized(text)
    weak_terms = _weak_short_terms(text, plan.core_terms, plan, normalized=True) if weak_terms is None else weak_terms
    return any(not any(_contains(phrase, term, plan) for term in weak_terms)
               and _match_spans(text, phrase, plan, limit=1, normalized=True) for phrase in plan.core_phrases)


def _all_short_hangul(terms, plan=None):
    return len(terms) >= 2 and all(
        any(_SHORT_HANGUL.fullmatch(form) for form in _forms(term, plan)) for term in terms)


def _near(text, terms, plan=None, *, weak_terms=None, window=80, normalized=False):
    if not normalized:
        text = _normalized(text)
    weak_terms = _weak_short_terms(text, terms, plan, normalized=True) if weak_terms is None and plan else weak_terms or []
    terms = [term for term in terms if term not in weak_terms]
    positions = sorted((start, index) for index, term in enumerate(terms)
                       for start, _ in _match_spans(text, term, plan, normalized=True))
    counts, left = {}, 0
    for position, index in positions:
        counts[index] = counts.get(index, 0) + 1
        while positions[left][0] <= position - window:
            previous = positions[left][1]
            counts[previous] -= 1
            if not counts[previous]:
                del counts[previous]
            left += 1
        if len(counts) >= max(2, _quorum(len(terms))):
            return True
    return False


def _exclusions(text, plan, view=None, *, positive=None):
    if not plan.exclude_terms:
        return 0, False
    view = view or _polarity_view(text)
    has_positive = (
        bool(_support(view, (*plan.core_terms, *plan.context_terms), plan)[0])
        if positive is None
        else bool(positive)
    )
    protected, active = 0, 0
    for term in plan.exclude_terms:
        for start, end in _match_spans(view.normalized, term, plan, normalized=True):
            # Only a syntactically denied/comparative object is protected.
            # Ordinary 'other exercises'/'do not arch your back' is unrelated.
            if has_positive and any(left <= start and end <= right for left, right in view["ranges"]):
                protected += 1
            else:
                active += 1
    return active, protected > 0


def _entity_signal(page, requested):
    observed, pending, count = [], [(page.get("structured_metadata", {}), 0)], 0
    while pending and count < 2000:
        value, depth = pending.pop()
        count += 1
        if depth > 8:
            continue
        if isinstance(value, dict):
            for key, child in list(value.items())[:64]:
                if isinstance(key, str) and key.casefold() in {"@type", "type", "types", "schema_type", "entity_type", "og:type"}:
                    observed.extend(item[:80] for item in (child if isinstance(child, list) else [child]) if isinstance(item, str))
                if key in {"property", "name"} and child == "og:type" and isinstance(value.get("value"), str):
                    observed.append(value["value"][:80])
                if isinstance(child, (dict, list)):
                    pending.append((child, depth + 1))
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value[:64])
    observed = list(dict.fromkeys(observed))[:8]
    record = page.get("structured_record") or {}
    if isinstance(record, dict) and record.get("provider") == "met":
        observed = ["met.collection_record", *observed][:8]
    kinds = sorted({_SCHEMA_TYPES[key] for item in observed
                    if (key := item.rsplit("/", 1)[-1].casefold()) in _SCHEMA_TYPES})
    status = "unspecified" if requested == "any" else "unknown" if not kinds else (
        "mixed" if requested in kinds and len(kinds) > 1 else "match" if requested in kinds else "conflict")
    return {"requested": requested, "observed_types": observed, "observed_entity_types": kinds, "match": status}


def rank_web_candidates(entries, plan, *, use_provider_prior=True):
    """Unread metadata is a ranked lead, not evidence for hard rejection."""
    if type(use_provider_prior) is not bool:
        raise ValueError("use_provider_prior must be a boolean.")
    rows = []
    for index, original in enumerate(entries):
        row = copy.deepcopy(original)
        title = str(row.get("title", ""))[:1000]
        snippet = str(row.get("snippet") or row.get("description") or "")[:2000]
        try:
            path = unquote(urlsplit(str(row.get("url", ""))).path)[:1000]
        except ValueError:
            path = ""
        text = title + "\n" + snippet + "\n" + path
        view = _polarity_view(text)
        matched, denied = _support(view, plan.core_terms, plan)
        context = _support(view, plan.context_terms, plan)[0]
        active, contrast = _exclusions(text, plan, view, positive=bool(matched or context))
        title_hits = matched_query_terms(title, plan)
        rows.append((index, row, view, matched, denied, context, active, contrast, title_hits))
    df = Counter(term for _, _, _, matched, _, _, _, _, _ in rows for term in matched)
    weights = {term: math.log(1 + (len(rows) + .5) / (df[term] + .5)) for term in plan.core_terms}
    total = sum(weights.values()) or 1
    for _, row, view, matched, denied, context, active, contrast, title_hits in rows:
        positive_text = view["positive"]
        coverage = sum(weights[term] for term in matched) / total
        weak_short = _weak_short_terms(positive_text, matched, plan, normalized=True)
        phrase = _phrase(positive_text, plan, weak_terms=weak_short, normalized=True)
        score = 1.2 * phrase + 2.5 * coverage
        score += 1.2 * sum(weights[term] for term in title_hits) / total
        weak_context = _weak_short_terms(positive_text, context, plan, normalized=True)
        score += .8 * len([term for term in context if term not in weak_context]) / max(1, len(plan.context_terms))
        score += 1.2 * sum(_contains(positive_text, term, plan, normalized=True) for term in plan.must_include) / max(1, len(plan.must_include))
        score -= .6 * len(denied) + .8 * active + .6 * len(weak_short)
        missing = [term for term in plan.core_terms if term not in matched]
        strong = not denied and not active and not weak_short and len(plan.core_terms) >= 2 and (
            len(matched) == len(plan.core_terms) or len(plan.core_terms) >= 3 and coverage >= .6 or phrase)
        row["meta_tier"] = "demoted_meta" if active or denied and len(denied) >= max(1, len(matched)) else (
            "strong_meta" if strong else "neutral_meta")
        row["intent_alignment"] = {"score": round(score, 4), "eligible": True,
            "reason": "unread_metadata_soft_rank", "matched_terms": matched, "missing_terms": missing,
            "missing_must_include": [term for term in plan.must_include if not _contains(positive_text, term, plan, normalized=True)],
            "denied_only_terms": denied, "contrastive_mention": contrast,
            "weak_short_terms": weak_short,
            "weak_context_terms": weak_context,
            "metadata_is_body_evidence": False, "deprioritized_partial": bool(missing)}
    has_strong = any(row[1]["meta_tier"] == "strong_meta" for row in rows)
    for index, row, view, matched, _, context, _, _, _ in rows:
        if (has_strong and (row["intent_alignment"]["weak_short_terms"]
                or len(plan.core_terms) >= 2 and len(matched) <= 1
                and not context and not any(_contains(view["positive"], m, plan, normalized=True) for m in plan.must_include)
                and len(str(row.get("snippet") or row.get("description") or "")) >= 60)):
            row["meta_tier"] = "demoted_meta"
        row["provider_rank"] = index
        raw_local = row.get("provider_local_rank")
        local_rank = raw_local if type(raw_local) is int and raw_local >= 0 else index
        row["provider_local_rank"] = local_rank
        prior = .8 / (1 + .5 * local_rank) if use_provider_prior else 0
        row["intent_alignment"]["provider_prior"] = round(prior, 4)
        row["intent_alignment"]["score"] = round(row["intent_alignment"]["score"] + prior, 4)
    ordered = sorted(rows, key=lambda item: (-item[1]["intent_alignment"]["score"], item[0]))
    summary = {"total": len(rows), "eligible": len(rows), "probes": 0, "deferred_probes": 0,
        "skipped_partial_term": 0, "skipped_missing_must": 0, "skipped_excluded_intent": 0,
        "deprioritized_partial_term": sum(bool(row[1]["intent_alignment"]["missing_terms"]) for row in rows)}
    return [item[1] for item in ordered], summary


def has_active_candidate_exclusion(row, plan) -> bool:
    """Return True when unread candidate metadata contains an active excluded term."""
    if not getattr(plan, "exclude_terms", None):
        return False
    title = str(row.get("title", ""))[:1000]
    snippet = str(row.get("snippet") or row.get("description") or "")[:2000]
    try:
        path = unquote(urlsplit(str(row.get("url", ""))).path)[:1000]
    except ValueError:
        path = ""
    text = title + "\n" + snippet + "\n" + path
    view = _polarity_view(text)
    active, _ = _exclusions(text, plan, view)
    return bool(active)


def select_candidates_for_read(candidates, max_pages):
    """Share the existing read slots between provider order and intent leads.

    Metadata never certifies a body. No extra read slots or hidden retries are
    introduced; every unselected lead remains actionable to the caller.
    """
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max_pages must be a positive integer.")
    rows = list(candidates)
    provider = sorted(rows, key=lambda row: row["provider_rank"])
    for row in rows:
        row["selection_reason"] = "not_read_demoted_metadata" if row["meta_tier"] == "demoted_meta" else "not_read_page_limit"
    if not provider:
        return []
    def score(row):
        return row.get("intent_alignment", {}).get("score", 0)
    strong = sorted((row for row in rows if row["meta_tier"] == "strong_meta"), key=score, reverse=True)
    ordinary = [row for row in provider if row["meta_tier"] != "demoted_meta"]
    head = provider[0]
    better = strong[0] if strong else ordinary[0] if ordinary else head
    intent_first = (head["meta_tier"] == "demoted_meta" and better is not head
                    or strong and strong[0] is not head and score(strong[0]) - score(head) >= 1.8)
    first = better if intent_first else head
    selected = [first]
    first["selection_reason"] = "selected_intent_top" if intent_first else "selected_provider_guard"
    multi_provider = len({row.get("source_engine") for row in rows if row.get("source_engine")}) > 1
    if not multi_provider:
        if max_pages >= 2:
            remaining = [row for row in ordinary if row is not first]
            alternatives = [row for row in strong if row is not first]
            second = alternatives[0] if first is head and alternatives else remaining[0] if remaining else None
            if second is not None:
                selected.append(second)
                second["selection_reason"] = "selected_intent_top" if first is head and alternatives else "selected_provider_guard"
        rest = sorted((row for row in rows if not any(row is picked for picked in selected)),
                      key=lambda row: (row["meta_tier"] == "demoted_meta", -score(row), row["provider_rank"]))
        for row in rest[:max(0, max_pages - len(selected))]:
            row["selection_reason"] = "selected_hybrid"
            selected.append(row)
        return selected
    represented = {first.get("source_engine")} if first.get("source_engine") else set()
    while len(selected) < max_pages:
        if len(selected) == 1:
            remaining = [row for row in ordinary if not any(row is picked for picked in selected)]
            alternatives = [row for row in strong if not any(row is picked for picked in selected)]
            default_next = alternatives[0] if first is head and alternatives else remaining[0] if remaining else None
            if default_next is None:
                pool = sorted((row for row in rows if not any(row is picked for picked in selected)),
                              key=lambda row: (row["meta_tier"] == "demoted_meta", -score(row), row["provider_rank"]))
                default_next = pool[0] if pool else None
        else:
            pool = sorted((row for row in rows if not any(row is picked for picked in selected)),
                          key=lambda row: (row["meta_tier"] == "demoted_meta", -score(row), row["provider_rank"]))
            default_next = pool[0] if pool else None
        if default_next is None:
            break
        picked = default_next
        if default_next.get("source_engine") in represented:
            unrepresented = [
                row for row in rows
                if not any(row is picked_row for picked_row in selected)
                and row["meta_tier"] != "demoted_meta"
                and row.get("source_engine")
                and row.get("source_engine") not in represented
                and (score(row) >= score(default_next) - 1.5
                     or row["meta_tier"] == "strong_meta"
                     or (type(row.get("provider_local_rank")) is int and row["provider_local_rank"] == 0))
            ]
            if unrepresented:
                unrepresented.sort(key=lambda row: (
                    -score(row),
                    row["provider_local_rank"] if type(row.get("provider_local_rank")) is int and row["provider_local_rank"] >= 0 else row["provider_rank"],
                    row["provider_rank"],
                ))
                picked = unrepresented[0]
        if len(selected) == 1:
            picked["selection_reason"] = (
                "selected_intent_top" if picked["meta_tier"] == "strong_meta" and first is head else "selected_provider_guard"
            )
        else:
            picked["selection_reason"] = "selected_hybrid"
        selected.append(picked)
        if picked.get("source_engine"):
            represented.add(picked["source_engine"])
    return selected


_WEAK_EXCERPT_REASONS = frozenset({"short_compound_only", "bare_meaning_unverified",
    "partial_meaning_support", "weak_nonadjacent_context"})
_GAP_EXCERPT_REASONS = frozenset({"partial_term_only", "metadata_only_match"})


def can_excerpt_unverified(alignment):
    """Allow only lexical gaps or explicitly weak eligible sources, never hard conflicts."""
    return bool(alignment.get("eligible") and alignment.get("support_level") == "weak_unverified"
        and alignment.get("reason") in _WEAK_EXCERPT_REASONS or not alignment.get("eligible")
        and alignment.get("reason") in _GAP_EXCERPT_REASONS)


def build_unverified_excerpt(page, alignment, plan, *, archive_saved=False, omission_reason=None):
    """Expose an omitted source for a separate reading decision, not citation."""
    if not can_excerpt_unverified(alignment):
        return None
    text = str(page.get("markdown") or "")
    if not text:
        return None
    position = first_query_match_position(text, plan)
    start = max(0, (position or 0) - 200)
    end = min(len(text), start + 1200)
    weak = bool(alignment.get("eligible"))
    return {"url": page["url"], "title": page.get("title", ""), "text": text[start:end],
        "char_range": [start, end], "content_sha256": page["devdocs"]["content_sha256"],
        "raw_sha256": page["devdocs"].get("raw_sha256"), "reason": alignment["reason"],
        "support_level": "weak_unverified" if weak else "unverified_lexical_gap", "semantic_truth_verified": False,
        **({"omission_reason": omission_reason, "weak_short_terms": alignment.get("weak_short_terms", [])} if weak else {}),
        "matched_terms": alignment["matched_terms"], "missing_terms": alignment["missing_terms"],
        "archive_saved": archive_saved, "verification_warning": (
            "Weak lexical/structural support; omitted from selected sections. Read the source and verify the intended meaning before citing."
            if weak else "Not an aligned passage. Read the source and verify the intended meaning before citing."),
        **({"read_archive_hint": {"url": page["url"], "offset": end}} if archive_saved else {}),
        "escalation_hint": {"tool": "scrape_url", "url": page["url"]}}


def evaluate_document_alignment(page, plan):
    title, body = str(page.get("title") or ""), str(page.get("markdown") or "")
    body_view, title_view = _polarity_view(body), _polarity_view(title)
    body_positive, denied = _support(body_view, plan.core_terms, plan)
    body_context, denied_context = _support(body_view, plan.context_terms, plan)
    title_positive = _support(title_view, plan.core_terms, plan)[0]
    title_context = _support(title_view, plan.context_terms, plan)[0]
    comparison = _comparison_query(plan)
    matched = list(dict.fromkeys([term for term in (*title_positive, *body_positive)
                                 if comparison or term not in denied]))
    context = list(dict.fromkeys([term for term in (*title_context, *body_context)
                                 if comparison or term not in denied_context]))
    if comparison:
        matched = list(dict.fromkeys([*matched, *denied]))
    needs_joined = bool(plan.must_include or any(_SHORT_HANGUL.fullmatch(form)
        for term in (*matched, *context) for form in _forms(term, plan)))
    observed_positive = title_view["positive"] + "\n" + body_view["positive"] if needs_joined else ""
    weak_context = _weak_short_terms(observed_positive, context, plan, normalized=True) if observed_positive else []
    context = [term for term in context if term not in weak_context]
    must_missing = [term for term in plan.must_include if not _contains(observed_positive, term, plan, normalized=True)
                    or term in denied or term in denied_context]
    active, contrast = _exclusions(body, plan, body_view, positive=bool(body_positive or body_context))
    title_active = _exclusions(title, plan, title_view, positive=bool(title_positive or title_context))[0]
    active += title_active
    signal = _entity_signal(page, plan.entity_type)
    weak_short = _weak_short_terms(observed_positive, matched, plan, normalized=True) if observed_positive else []
    body_positive_text = body_view["positive"]
    phrase = _phrase(body_positive_text, plan, weak_terms=weak_short, normalized=True)
    coverage = len(matched) / max(1, len(plan.core_terms))
    phrase_count = sum(len(_match_spans(body_positive_text, value, plan, normalized=True)) for value in plan.core_phrases)
    discriminating = [term for term in plan.context_terms if any(char.isalpha() for char in term)
                      and not any(_contains(term, core, plan) and _contains(core, term, plan) for core in plan.core_terms)]
    context_ok = bool(set(context) & set(discriminating))
    must_extra = any(_contains(observed_positive, term, plan, normalized=True) and not _weak_short_terms(observed_positive, _tokens(term), plan, normalized=True) and any(
        word not in plan.core_terms and word not in _GRAMMAR for word in _tokens(term)) for term in plan.must_include)
    strong_exclusion_context = (len(plan.core_terms) >= 2 and _enough(matched, plan)
                                or context_ok or must_extra or signal["match"] in {"match", "mixed"})
    hard_exclusion = bool(active and (not strong_exclusion_context
        or title_active and len(title_positive) < max(1, len(plan.core_terms) / 2)
        or active >= 2 and active > max(1, phrase_count + len(context))))
    denied_count = len(denied) + len(denied_context)
    denial_ratio = denied_count / max(1, len(matched) + len(context) + denied_count)
    denial_conflict = bool(not comparison and body_view["complete"] and denied_count >= 2
        and (len(denied) >= len(matched) or denial_ratio >= .35 and not context))
    eligible, level, reason = True, "medium", "positive_lexical_support"
    corroborated_three = (
        len(plan.core_terms) == 3 and len(matched) >= 2 and phrase
        and not denied and not weak_short and signal["match"] != "conflict"
        and (context_ok or must_extra or signal["match"] == "match")
    )
    short_pair_guard = _all_short_hangul(plan.core_terms, plan) and not (context_ok or must_extra or signal["match"] == "match")
    title_context_ok = (
        len(title_positive) == len(plan.core_terms)
        and bool(body_positive or body_context or must_extra)
        and (not short_pair_guard
             or _phrase(title_view["positive"], plan, weak_terms=weak_short, normalized=True)
             or _near(title_view["positive"], plan.core_terms, plan, weak_terms=weak_short, window=16, normalized=True))
    )
    near_window = 32 if len(plan.core_terms) == 2 and short_pair_guard else 160
    paragraph_multi_ok = (
        len(matched) >= 3 and len(body_positive) >= 3
        and not weak_short and not denied and signal["match"] != "conflict"
    )
    if must_missing:
        eligible, level, reason = False, "mismatch", "missing_must_include"
    elif hard_exclusion:
        eligible, level, reason = False, "mismatch", "excluded_by_intent"
    elif denial_conflict:
        eligible, level, reason = False, "mismatch", "topical_denial_conflict"
    elif len(plan.core_terms) == 1 and discriminating and not context_ok and not must_extra and signal["match"] not in {"match", "mixed"}:
        eligible, level, reason = False, "mismatch", "unverified_bare_context"
    elif plan.core_terms and not body_positive and not body_context and not must_extra and not comparison:
        eligible, level, reason = False, "mismatch", "metadata_only_match"
    elif plan.core_terms and not _enough(matched, plan):
        eligible, level, reason = False, "mismatch", "partial_term_only"
    elif weak_short:
        level, reason = "weak", "short_compound_only"
    elif len(plan.core_terms) == 1 and not context_ok and not must_extra and signal["match"] not in {"match", "mixed"}:
        level, reason = "weak", "bare_meaning_unverified"
    elif denied or signal["match"] == "conflict" or (len(plan.core_terms) <= 3 and coverage < 1 and not corroborated_three):
        level, reason = "weak", "partial_meaning_support"
    elif (coverage == 1 if len(plan.core_terms) <= 3 else coverage >= .65) and (phrase or title_context_ok):
        level, reason = "strong", "phrase_match" if phrase else "title_context"
    elif (not phrase and not paragraph_multi_ok
          and not _near(body_positive_text, plan.core_terms, plan, weak_terms=weak_short, window=near_window, normalized=True)
          and not context_ok and not must_extra):
        level, reason = "weak", "weak_nonadjacent_context"
    score = 3 * coverage + 2.5 * phrase + .8 * len(title_positive) / max(1, len(plan.core_terms))
    score += 1.4 * len(context) / max(1, len(plan.context_terms))
    score += .8 if signal["match"] in {"match", "mixed"} else -.5 if signal["match"] == "conflict" else 0
    score -= 1.5 * len(denied) + .8 * active
    support_level = {"strong": "strong", "medium": "moderate", "weak": "weak_unverified", "mismatch": "mismatch"}[level]
    return {"eligible": eligible, "level": level, "support_level": support_level,
        "score": round(max(0, score), 4), "matched_terms": matched,
        "missing_terms": [term for term in plan.core_terms if term not in matched],
        "positive_body_terms": body_positive, "positive_context_terms": context,
        "weak_short_terms": weak_short,
        "weak_context_terms": weak_context,
        "denied_only_terms": denied, "denied_only_context_terms": denied_context,
        "topic_analysis_complete": body_view["complete"], "missing_must_include": must_missing,
        "reason": reason, "contrastive_mention": contrast, "entity_signal": signal,
        "incidental_exclusion_mentions": active if eligible else 0,
        "semantic_truth_verified": False}


def section_alignment(text, heading_path, plan, document_alignment, *, token_count=0, protected=False, view=None):
    view = view if view is not None else _polarity_view(text)
    body_matched, denied = _support(view, plan.core_terms, plan)
    headings = _matched(" ".join(heading_path), plan.core_terms, plan)
    comparison = _comparison_query(plan)
    matched = list(dict.fromkeys([*body_matched, *(term for term in headings if comparison or term not in denied)]))
    if comparison:
        matched = list(dict.fromkeys([*matched, *denied]))
    section_context = _support(view, plan.context_terms, plan)[0]
    active, _ = _exclusions(text, plan, view, positive=bool(body_matched or section_context))
    positive_text = view["positive"]
    weak_short = _weak_short_terms(positive_text, matched, plan, normalized=True)
    phrase = _phrase(positive_text, plan, weak_terms=weak_short, normalized=True)
    strong_document = document_alignment.get("level") == "strong"
    eligible = bool(document_alignment.get("eligible", True) and (matched or not plan.core_terms))
    if not comparison and denied and not matched:
        eligible = False
    if active >= 2 and not phrase:
        eligible = False
    coverage = len(matched) / max(1, len(plan.core_terms))
    multiplier = coverage ** 1.5 if plan.core_terms else .5
    if strong_document and matched:
        multiplier = max(multiplier, .7)
    if active == 1:
        multiplier *= .6
    if weak_short:
        multiplier *= .35
    if not protected and (token_count or len(_tokens(text))) < 15 and coverage < 1:
        multiplier *= .45
    section_window = (
        32 if len(plan.core_terms) == 2 and _all_short_hangul(plan.core_terms, plan)
        and not document_alignment.get("positive_context_terms") and not plan.must_include
        and document_alignment.get("entity_signal", {}).get("match") != "match" else 80
    )
    bonus = 2.5 * phrase + 1.0 * _near(positive_text, plan.core_terms, plan, weak_terms=weak_short, window=section_window, normalized=True)
    weak_context = _weak_short_terms(positive_text, section_context, plan, normalized=True)
    bonus += .6 * len([term for term in section_context if term not in weak_context]) / max(1, len(plan.context_terms))
    signal = document_alignment.get("entity_signal", {}).get("match")
    bonus += .6 if signal in {"match", "mixed"} else -.2 if signal == "conflict" else 0
    level = "mismatch" if not eligible else "weak" if weak_short else "strong" if coverage == 1 and not denied else "medium" if strong_document else "weak"
    return {"eligible": eligible, "score_multiplier": round(multiplier, 4), "score_bonus": round(bonus, 4),
            "matched_terms": matched, "denied_only_terms": denied, "weak_short_terms": weak_short, "level": level}


def intent_diagnostics(plan, candidates, alignments):
    rows = list(candidates)
    alignment_rows = list(alignments.values()) if isinstance(alignments, dict) else list(alignments)
    senses = []
    for alignment in alignment_rows:
        signal = alignment.get("entity_signal", {})
        for kind in signal.get("observed_entity_types", []):
            if kind not in senses:
                senses.append(kind)
    titles = [set(_core(_tokens(str(row.get("title") or "")[:300] + " " + str(row.get("snippet") or "")[:300]), 16))
              - set(plan.core_terms) for row in rows[:15]]
    pairs = [len(a & b) / max(1, len(a | b)) for index, a in enumerate(titles) for b in titles[index + 1:] if a or b]
    dispersion = (len(senses) >= 2 or len(titles) >= 2 and pairs and sum(pairs) / len(pairs) < .12
                  or any(row.get("reason") == "topical_denial_conflict" for row in alignment_rows))
    bare = plan.clarity == "ambiguous_bare"
    eligible = sum(bool(row.get("intent_alignment", {}).get("eligible", True)) for row in rows)
    confidence = "low" if bare or not alignment_rows else (
        "high" if any(row.get("level") == "strong" and row.get("eligible") for row in alignment_rows) else "medium"
        if any(row.get("eligible") for row in alignment_rows) else "low")
    observations = [{"entity_type": value[:40]} for value in senses[:4]]
    if not observations and dispersion:
        observations = [{"title": str(row.get("title") or "")[:100]} for row in rows[:4]]
    reasons = [row.get("intent_alignment", {}).get("reason") for row in rows
               if row.get("intent_alignment", {}).get("eligible") is False]
    return {"clarity": plan.clarity, "clarification_needed": bool(bare and dispersion), "context_needed": bare,
        "alignment_confidence": confidence, "confidence_kind": "lexical_structural_support",
        "query_plan": plan.as_dict(),
        "candidate_filter": {"total": len(rows), "eligible": eligible, "skipped": len(rows) - eligible,
            "skipped_partial_term": reasons.count("partial_term_only_in_metadata"),
            "skipped_missing_must": reasons.count("missing_must_include"),
            "skipped_excluded_intent": reasons.count("excluded_by_intent"),
            "deprioritized_partial_term": sum(bool(row.get("intent_alignment", {}).get("missing_terms")) for row in rows)},
        "observed_senses": observations,
        "caller_handoff": {"semantic_truth_verified": False, "verification_required": True,
            "reasons": list(dict.fromkeys([*( ["unspecified_bare_context"] if bare else []),
                *( ["partial_term_coverage"] if any(row.get("missing_terms") for row in alignment_rows) else []),
                *( ["topical_denial_observed"] if any(row.get("denied_only_terms") or row.get("denied_only_context_terms")
                    for row in alignment_rows) else [])])),
            "action_hint": "Before citing, read the exact source passages and check the user's intended meaning; "
                           "discard off-sense passages or refine the query without losing context."},
        "note": "Deterministic lexical/structural alignment only, not semantic truth verification. "
                "Bare input leaves context unspecified; observed diversity does not establish intended meaning. "
                "Contrastive exclusions use a bounded local lexical heuristic. "
                "Particle and regular-plural variants are limited index matches, not full morphology."}
