"""Search terms of a documentation request, and the order of addresses they suggest."""

from __future__ import annotations

from collections import Counter
import math
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .korean_match import AUXILIARY_WEIGHT, auxiliary_matches, auxiliary_terms
from .query_intent import PreparedText, matched_query_terms, weekday_schedule_term

_TOKEN = re.compile(r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*|\d[\d,]*(?:\.\d+)?(?:[MmKk])?|[^\W_]+", re.UNICODE)
_NUMERIC_MILLION_RE = re.compile(r"(?i)\b1\s+million\b")
_NUMERIC_1M_RE = re.compile(r"(?i)\b1m\b")
_QUOTED_ID_RE = re.compile(r'''([`'"])(--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*)\1''')
_SPLIT_DELIM_RE = re.compile(r"[-_.:/]+")
_HANGUL_TERM_RE = re.compile(r"[가-힣]{2,32}")
_MOJIP_SPACE_RE = re.compile(r"모집\s+안내")
_EXT_RE = re.compile(r"\.(?:md|mdx|html?)$", re.I)
# Conversational grammar is not a documentation topic. Negations and technical
# identifiers remain searchable; this affects ranking only, never source text.
_QUERY_GRAMMAR = frozenset("a an the and or of to for from with by on in at as is are was were be been being "
    "do does did how what which who when where can could would should i we you your my our me it its "
    "this that these those please have has had will may into through than then there specific particular".split())


def tokenize(text: str) -> list[str]:
    # Deduplicate while streaming rather than retaining every repeated word of
    # a multi-megabyte page before creating the tiny unique-token dictionary.
    tokens = dict.fromkeys(match.group().casefold() for match in _TOKEN.finditer(text))
    # Numeric equivalence affects only the index/query, never the stored source.
    normalized = _NUMERIC_MILLION_RE.sub("1000000", text)
    normalized = _NUMERIC_1M_RE.sub("1000000", normalized)
    normalized = normalized.replace("1,000,000", "1000000")
    if normalized != text:
        tokens.update(dict.fromkeys(match.group().casefold() for match in _TOKEN.finditer(normalized)))
    return list(tokens)


def _quoted_identifiers(text: str) -> set[str]:
    return {match.group(2).casefold() for match in _QUOTED_ID_RE.finditer(text)}


def _ranking_and_exact_tokens(text: str, *, preserve=(), normalized: str | None = None,
                              pretokenized: list[str] | None = None) -> tuple[list[str], list[str]]:
    """Return expanded ranking terms and the original tokens for exact-match weights.

    For example auto-compact also matches 'auto compact', while --auto-compact
    remains an exact identifier. No stemming or source rewriting is performed.
    """
    text = normalized if normalized is not None else unicodedata.normalize("NFC", text)
    exact = pretokenized if pretokenized is not None else tokenize(text)
    result = []
    for token in exact:
        result.append(token)
        result.extend(part for part in _SPLIT_DELIM_RE.split(token) if part)
    explicit = set(preserve) | _quoted_identifiers(text)
    # Limited Korean substring matching is an index operation; source bytes,
    # section text and char offsets are untouched. No translation or stemming.
    for term in sorted(preserve)[:64]:
        if _HANGUL_TERM_RE.fullmatch(term) and term in text:
            result.append(term)
        elif term == "모집안내" and _MOJIP_SPACE_RE.search(text):
            result.append(term)
    meaningful = [token for token in result if token not in _QUERY_GRAMMAR or token in explicit]
    # Standalone language keywords (is/and/or/...) are legitimate technical
    # queries. Explicit inline-code/quoted identifiers also survive a question.
    return list(dict.fromkeys(meaningful or result)), exact


def _ranking_tokens(text: str, *, preserve=(), normalized: str | None = None,
                    pretokenized: list[str] | None = None) -> list[str]:
    return _ranking_and_exact_tokens(text, preserve=preserve, normalized=normalized,
                                     pretokenized=pretokenized)[0]


def _matching_tokens(text, terms, auxiliary=(), *, plan=None, view=None, schedule=False):
    tokens, exact = map(set, _ranking_and_exact_tokens(text, preserve=terms))
    weights = {}
    for match in auxiliary_matches(text, auxiliary):
        for part in match.term.parts:
            if part in terms:
                tokens.add(part)
                if part not in exact:
                    weights[part] = AUXILIARY_WEIGHT
    if plan is not None:
        if schedule and view is None:
            view = PreparedText(text, markdown=True)
        supported = set(matched_query_terms(text, plan, terms, view=view))
        if schedule and (day := weekday_schedule_term(view, plan, supported)) in terms:
            supported.add(day)
        tokens.difference_update(terms - supported)
        for term in supported:
            tokens.add(term)
            if term not in exact:
                weights[term] = min(weights.get(term, 1), AUXILIARY_WEIGHT)
    return tokens, weights


def rank_candidates(entries: list[dict], query: str) -> list[dict]:
    """Metadata-only BM25; title/path weights favor focused documentation pages."""
    terms = set(_ranking_tokens(query))
    explicit = _quoted_identifiers(query)
    auxiliary = auxiliary_terms(query)
    fields = []
    for row in entries:
        title, title_weights = _matching_tokens(row.get("title", ""), terms, auxiliary)
        description, description_weights = _matching_tokens(row.get("description", ""), terms, auxiliary)
        parts = urlsplit(row["url"])
        path = unquote(parts.path + " " + parts.query)
        path = _EXT_RE.sub("", path)
        location, location_weights = _matching_tokens(path, terms, auxiliary)
        counts = Counter({token: 3 * (token in title) * title_weights.get(token, 1)
                          + (token in description) * description_weights.get(token, 1)
                          + 2 * (token in location) * location_weights.get(token, 1)
                          for token in title | description | location})
        fields.append(counts)
    df = Counter(term for counts in fields for term in terms if counts[term])
    average = sum(sum(counts.values()) for counts in fields) / max(1, len(fields))
    def score(counts):
        length = sum(counts.values())
        total = 0
        for term in terms & counts.keys():
            idf = math.log(1 + (len(fields) - df[term] + .5) / (df[term] + .5))
            frequency = counts[term]
            total += idf * frequency * 2.2 / (frequency + 1.2 * (.25 + .75 * length / max(1, average)))
            if term in explicit:
                total += 2
        return total
    ordered = sorted(zip(entries, fields), key=lambda pair: (-score(pair[1]), pair[0]["url"]))
    # Avoid spending the small read budget on both /guide and /guide.md. These
    # remain separate map entries/URLs, not an asserted canonical identity.
    # Defer another spelling of a path stem until distinct document paths have
    # had a chance to be read.
    first, repeated, stems = [], [], set()
    for row, _ in ordered:
        parts = urlsplit(row["url"])
        stem = (parts.scheme, parts.netloc, _EXT_RE.sub("", parts.path), parts.query)
        if stem in stems:
            repeated.append(row)
        else:
            stems.add(stem)
            first.append(row)
    return first + repeated
