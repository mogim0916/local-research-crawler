"""Small index-only language rules, not full morphology or translation.

Returned values never replace query/provider/source text. Ambiguous bare Korean
endings 이/로/란 are intentionally not stripped without contextual evidence.
"""

from functools import lru_cache
import re
import unicodedata
from itertools import islice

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
