"""Small index-only language rules, not full morphology or translation.

Returned values never replace query/provider/source text. Ambiguous bare Korean
endings 이/로/란 are intentionally not stripped without contextual evidence.
"""

from functools import lru_cache
import re
import unicodedata
from itertools import islice

from .korean_match import auxiliary_terms, compiled_aux_pattern

_LEX = re.compile(r"(?<![\w-])(?i:1[ \t]*million|1m|1000000|1,000,000)(?!\w)|"
                  r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*(?:['’][A-Za-z]+)*|"
                  r"-?\d[\d,]*(?:\.\d+)?(?:[A-Za-z가-힣]+)?(?:['’]s)?|[^\W_]+")
_PARTICLES = ("으로부터", "에게서는", "에서는", "에게서", "으로는", "이라는",
              "에서도", "으로도", "에게도", "부터도", "까지도",
              "에서만", "으로만", "에게만", "부터만", "까지만",
              "이란", "라는", "에서", "에게", "으로", "부터", "까지", "처럼", "보다",
              "에는", "에도", "에만", "에선",
              "들도", "들만", "은", "는", "을", "를", "의", "에")
# A closing quote gives an explicit word boundary even for particles that
# would be ambiguous inside a Korean name. Keep apostrophes inside words.
_QUOTE_PARTICLES = frozenset((*_PARTICLES, "이", "가", "과", "와", "로", "도", "만", "란", "라고", "이라고"))
_PARTICLE_ENDINGS = sorted(_QUOTE_PARTICLES | {unicodedata.normalize("NFD", p) for p in _QUOTE_PARTICLES})
_QUOTES = re.compile(
    r'''(?P<ticks>`{1,3})(?P<code>[^\r\n]{1,80}?)(?P=ticks)|"(?P<double>[^"\r\n]{1,80})"'''
    r'''|(?<!\w)(?:'(?P<single>[^'\r\n]{1,80})'|‘(?P<curly>[^’\r\n]{1,80})’'''
    r'''|“(?P<smart>[가-힣\u1100-\u11ff ]{1,80})”)'''
    r"(?=(?:" + "|".join(_PARTICLE_ENDINGS) + r")?(?!\w))"
)
_REQUEST = re.compile(r"(?:(?:알려|찾아|보여)(?:줘|주세요|줄래요?|주실래요?)|"
    r"(?:설명|정리|비교|요약)(?:해)?(?:줘|주세요|줄래요?|주실래요?)|"
    r"무엇(?:인가요?|인지|이야|일까요?|입니까)?|뭐(?:야|지|죠|예요|인가요)?|"
    r"어떤|어떻게|왜|언제|어디(?:서|에)?|누구(?:인가요|인지)?)")
_NONREGULAR = frozenset(("series", "species", "news", "means", "corps"))
_NEG_CONTRACTION = re.compile(r"([a-z]+)n't")
_POSSESSIVE_S = re.compile(r"[a-z0-9_][a-z0-9_.:-]*'s")
_CONTRACTION = re.compile(r"[a-z]+(?:'s|'t|'re|'ve|'ll|'d|'m)")
_MILLION_TOKEN = re.compile(r"1[ \t]*million|1m|1000000|1,000,000")
_HANGUL_STEM = re.compile(r"[가-힣]{2,}")
# Light-verb (하다/되다) endings on a noun of two or more syllables. The noun is
# an added matching form only; the question's own form always stays first.
_LIGHT_VERB_ENDINGS = ("하더라도", "하려면", "되려면", "합니다", "됩니다", "하지", "하는", "하면", "하여", "해야", "해서", "했던", "했다",
                       "되는", "되지", "되어", "한", "할", "된", "될")
_LATIN_STEM = re.compile(r"[a-z_][a-z0-9_.:-]{1,}")
_YEAR_SUFFIX = re.compile(r"(\d{3,4})(?:학년도|년도|년)")
_PLAIN_ALPHA = re.compile(r"[a-z]{4,40}")


def _nfc(text):
    return unicodedata.normalize("NFC", text)


def quoted_literals(text) -> list[str]:
    """Actual quote contents in source order; apostrophes inside words excluded."""
    return [next(value for value in (match.group("code"), match.group("double"),
            match.group("single"), match.group("curly"), match.group("smart")) if value is not None)
            for match in islice(_QUOTES.finditer(text), 8)]


def query_tokens(text) -> list[str]:
    """At most 128 NFC/casefold tokens, with no independent contraction tails."""
    text, result = _nfc(text), []
    quotes = [(match.start(), match.end()) for match in islice(_QUOTES.finditer(text), 8)]
    for match in _LEX.finditer(text):
        token = match.group().casefold()
        if len(token) > 80 or token in _QUOTE_PARTICLES and any(match.start() == right for _, right in quotes):
            continue
        protected = any(left <= match.start() and match.end() <= right for left, right in quotes)
        if not protected:
            token = token.replace("’", "'")
        values = [token]
        if not protected and "'" in token:
            if negative := _NEG_CONTRACTION.fullmatch(token):
                stem = {"wo": "will", "ca": "can", "sha": "shall", "ai": "be"}.get(negative[1], negative[1])
                values = [stem, "not"]
            elif _POSSESSIVE_S.fullmatch(token):
                values = [token[:-2]]
            elif _CONTRACTION.fullmatch(token):
                values = [token.rsplit("'", 1)[0]]
        elif not protected and token.startswith("1") and _MILLION_TOKEN.fullmatch(token):
            values = ["1000000"]
        result.extend(values[:128 - len(result)])
        if len(result) >= 128:
            break
    return result


@lru_cache(maxsize=1024)
def is_request_word(word) -> bool:
    """Recognize whole request/question forms; never delete content substrings."""
    return bool(_REQUEST.fullmatch(_nfc(word).casefold().strip().rstrip("?!.")))


@lru_cache(maxsize=1024)
def literal_variants(raw, *, protected=False) -> tuple[str, ...]:
    """Original index form plus a few conservative literal/inflection variants.

    Quotes protect the entire literal. Capital letters protect English plurals,
    while explicit Latin/code + Korean particles can still expose their stem.
    """
    raw, forms = _nfc(raw), []
    term = raw.casefold()
    if not term or len(term) > 80:
        return ()
    forms.append(term)
    if protected:
        return tuple(forms)
    if term.endswith(("'s", "’s")) and _POSSESSIVE_S.fullmatch(term.replace("’", "'")):
        forms.append(term[:-2])
    stripped = False
    for suffix in _PARTICLES:
        if not term.endswith(suffix):
            continue
        stem = term[:-len(suffix)]
        if _HANGUL_STEM.fullmatch(stem) or _LATIN_STEM.fullmatch(stem):
            forms.append(stem)
            stripped = True
            break
    # A script boundary makes these detachable from identifiers. Applying
    # the same rule to Hangul names would split 고양이, 카이로 and 사과.
    if not stripped and term.endswith(("도", "만", "이", "가", "과", "와", "로")):
        stem = term[:-1]
        if _LATIN_STEM.fullmatch(stem):
            forms.append(stem)
    if _HANGUL_STEM.fullmatch(term):
        for suffix in _LIGHT_VERB_ENDINGS:
            if term.endswith(suffix) and _HANGUL_STEM.fullmatch(stem := term[:-len(suffix)]):
                forms.append(stem)
                break
    for form in tuple(forms):
        year = _YEAR_SUFFIX.fullmatch(form)
        if year:
            forms.append(year[1])
    if _PLAIN_ALPHA.fullmatch(raw) and term not in _NONREGULAR:
        if term.endswith("ies") and len(term) >= 6:
            forms.append(term[:-3] + "y")
        elif term.endswith(("sses", "shes", "ches", "xes", "zes")):
            forms.append(term[:-2])
        elif term.endswith("s") and not term.endswith(("ss", "us", "is", "ics", "ous")):
            forms.append(term[:-1])
        elif not term.endswith(("s", "is", "us", "ics")):
            forms.append(term[:-1] + "ies" if term.endswith("y") and term[-2] not in "aeiou" else (
                term + "es" if term.endswith(("ch", "sh", "x", "z")) else term + "s"))
    return tuple(dict.fromkeys(forms))[:4]


_YEAR_NUMBER = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_YEAR_LABEL = re.compile(
    r"(?<!\S)(?P<year>(?:19|20)\d{2})(?:년도?(?:에는?|의|은)?)?(?=\s|$|[.,?？](?:\s|$))"
)
_YEAR_REFERENCE = re.compile(
    r"\b(?:published|publication|posted|updated|issued|effective|released|copyright"
    r"|academic|edition|model|code|id|named|titled)\b|게시|발행|발효|시행|적용|공고일|등록일"
    r"|모델|코드|명칭|학년도|\d{1,2}월|[©“”‘’《》『』\x22\x60\[\]]|(?<!\w)'"
)
_YEAR_RANGE_OR_EXCLUSION = re.compile(
    r"\b(?:since|before|after|until|through|onwards?|except|excluding)\b"
    r"|\bnot(?: in)?\s+(?=(?:19|20)\d{2})"
    r"|이전|이후|부터|까지|제외|말고|빼고"
)


def _single_year_label(text):
    """Only a freestanding, unambiguous year can distinguish parallel headings."""
    mark = _YEAR_LABEL.search(text)
    if (mark and len(set(_YEAR_NUMBER.findall(text))) == 1
            and not _YEAR_RANGE_OR_EXCLUSION.search(text) and not _YEAR_REFERENCE.search(text)):
        return mark["year"]


_HAS_ASCII_ALNUM_RE = re.compile(r"[a-z0-9]")
_HAS_HANGUL_RE = re.compile(r"[가-힣]")
# Conservative evidence strength only, not morphological rewriting. In
# particular 인/적/장/화 are not endings here: 사회인/사회적/운동장/운동화
# must remain discoverable without certifying 사회/운동 as whole concepts.
_SOURCE_PARTICLES = (r"(?:들)?(?:으로부터|로부터|에게서|한테서|으로서|으로써|로서|로써|"
    r"께서|께|에게|한테|에서|에선|까지|부터|보다|처럼|으로|로|에|을|를|이|가|와|과|랑|의)?"
    r"(?:은|는|도|만|부터|까지|조차|마저|라도){0,2}(?:의)?")
_SOURCE_PREDICATES = (r"이라는|이란|라는|란|이다|입니다|이었다|였다|이고|이며|이지만|이라고|이라면|"
    r"이나|이든|인지|인가|하다|한다|하는|하며|하고|하지만|해서|했다|해요|하세요")
_RIGHT_END = rf"(?=$|[^\w]|(?:{_SOURCE_PARTICLES}|{_SOURCE_PREDICATES})(?!\w))"


def _normalized(value):
    return unicodedata.normalize("NFC", value).casefold()


@lru_cache(maxsize=1024)
def _pattern(term):
    term = _normalized(term)
    if term in {"1m", "1000000", "1,000,000", "1 million"}:
        return r"(?<!\w)(?:1m|1000000|1,000,000|1\s+million)(?!\w)"
    pattern = r"[ \t]{0,4}".join(re.escape(part) for part in term.split())
    if _HAS_ASCII_ALNUM_RE.search(term) and not _HAS_HANGUL_RE.search(term):
        pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
    if term.startswith("\\"):
        pattern = r"(?<!\\)" + pattern
    if term.endswith("\\"):
        pattern += r"(?!\\)"
    return pattern


@lru_cache(maxsize=1024)
def _compiled_pattern(term):
    return re.compile(_pattern(term))


@lru_cache(maxsize=1024)
def _compiled_right_pattern(pattern):
    return re.compile("(?:" + pattern + ")" + _RIGHT_END)


def _forms(term, plan):
    normalized = _normalized(term)
    return plan._alias_lookup.get(normalized, (normalized,)) if plan else (normalized,)


def _patterns(term, plan, *, right_bounded=False):
    parts = term.split()
    part_forms = tuple(_forms(part, plan) for part in parts) if len(parts) > 1 else ()
    return _compiled_patterns(_forms(term, plan), part_forms, bool(_HAS_HANGUL_RE.search(term)), right_bounded)


@lru_cache(maxsize=1024)
def _compiled_patterns(forms, part_forms, hangul, right_bounded):
    # Keys contain only the exact term and component forms, never input text.
    patterns = []
    if part_forms:
        options = ["(?:" + "|".join(re.escape(form) for form in variants) + ")" for variants in part_forms]
        pattern = r"[ \t]{0,4}".join(options)
        if not hangul and not right_bounded:
            pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
        if forms[0].startswith("\\"):
            pattern = r"(?<!\\)" + pattern
        if forms[0].endswith("\\"):
            pattern += r"(?!\\)"
        patterns.append(_compiled_right_pattern(pattern) if right_bounded else re.compile(pattern))
    compile_aux = _compiled_right_pattern if right_bounded else compiled_aux_pattern
    for form in forms:
        patterns.append(_compiled_right_pattern(_pattern(form)) if right_bounded else _compiled_pattern(form))
        compact = "".join(form.split())
        patterns.extend(compile_aux(aux.pattern) for aux in auxiliary_terms(form)
                        if "".join(aux.literal.split()) == compact)
    return tuple(dict.fromkeys(patterns))


def _match_spans(text, term, plan=None, *, limit=32, normalized=False, right_bounded=False):
    """Shared bounded positions in NFC/casefold text; never source offsets."""
    normalized = text if normalized else _normalized(text)
    patterns = _patterns(term, plan, right_bounded=right_bounded)
    if limit == 1:
        first = min((match.span() for pattern in patterns if (match := pattern.search(normalized))), default=None)
        return [first] if first is not None else []
    found = {match.span() for pattern in patterns for match in islice(pattern.finditer(normalized), limit)}
    return sorted(found)[:limit]


def _contains(text, term, plan=None, *, normalized=False):
    text = text if normalized else _normalized(text)
    return any(pattern.search(text) for pattern in _patterns(term, plan))


def _must_match_term(term):
    """Use outer quotes as delimiters while preserving the caller's term."""
    closing_quote = {'"': '"', "'": "'", "“": "”", "‘": "’"}.get(term[0])
    if closing_quote and term.endswith(closing_quote) and (inner := term[1:-1].strip()):
        return inner
    return term


def _matched(text, terms, plan=None, *, normalized=False):
    text = text if normalized else _normalized(text)
    return [term for term in terms if _contains(text, term, plan, normalized=True)]


def _quorum(size):
    return min(2, size)


def _enough(matched, plan):
    # Minimum positive lexical evidence, never an arbitrary first-word gate.
    return len(matched) >= _quorum(len(plan.core_terms)) and (
        len(plan.core_terms) < 3 or any(char.isalpha() for term in matched for char in term))
