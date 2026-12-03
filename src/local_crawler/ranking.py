"""Deterministic cross-source relevance ranking and compact projection for literature pools.

Pure functions: no network, no clock (callers pass ``now_year``), no model calls.
Providers each return their own relevance order. This module fuses them with
transparent, documented signals so that an off-topic top hit of one index does
not outrank an on-topic, widely cited work from another.

Final order is a blend of relevance and influence, restricted to on-topic records:

0. Term weights. Query terms are not equal: generic words ("effect", "model", "연구", "원인") occur
   in most records of the pool, the phenomenon that defines the question in few. Each term gets a
   smoothed inverse document frequency over the candidate pool (title + abstract, same stemming
   and Hangul matching): ``idf = log((N + 1) / (df + 0.5))``. Terms absent from the whole pool
   carry no weight (nobody can match them). Weights are normalized to sum to 1 and shrunk toward
   uniform for small pools: ``w = lam * idf / sum(idf) + (1 - lam) / k`` with ``lam = N / (N + 10)``.
   A pool is retrieved for the query, so a decisive term can be common in it and a generic word rare;
   a short fixed list of topic-free words (``_GENERIC_WORDS``, ``_GENERIC_HANGUL``) therefore keeps only
   ``GENERIC_TERM_FACTOR`` (0.4) of its weight and is never the decisive term.
1. On-topic gate. A record passes when at least ``ON_TOPIC_MIN_COVERAGE`` (0.5) of the total term
   weight occurs in its title or abstract. In addition, when the query has at least three terms and
   the pool singles out one decisive term (the highest-idf term with ``DISCRIMINATIVE_MIN_DF`` or
   more matching records, present in at most half the pool, and at least 10 % higher idf than the
   next term; pools under ``DISCRIMINATIVE_MIN_POOL`` records never single one out), a record
   missing that term passes only with weighted coverage of ``DISCRIMINATIVE_OVERRIDE`` (0.85) or
   more. Records that fail the gate stay below every record that passes it (those matching no term
   at all come last).
2. Relevance order, best first (every signal in 0..1 before weighting)::

    score = 2.0 * title_coverage        weighted share of query terms found in the title
          + 1.5 * text_coverage         weighted share found in title or abstract
          + 0.75 * title_phrase         adjacent query-term pairs that are adjacent in the title
          + 0.5 * abstract_phrase       the same measure over the abstract
          + 1.5 * citation_prior        log(1 + cited_by) / log(1 + pool maximum); missing = pool median
          + 1.0 * rank_fusion           reciprocal-rank fusion of provider ranks / best value in the pool
          + 0.5 * recency               only when year_from is set or the query asks for recent work
          - type_penalty                2.0 peer-review/paratext/erratum/component-like, 0.8 editorial/letter/book review

3. Influence order over the gated records: citation count (log scale, discounted to 60-100 %
   by title coverage so that records which only mention the topic in passing rank lower) first,
   relevance as the tie-breaker. Records with unknown citations, peer-review/paratext-like records and works below
   a small citation floor (``INFLUENCE_MIN_CITATIONS``) are not influence candidates, so they can
   only enter by relevance. When ``year_from`` is set or the query asks for recent work the
   influence measure is citations per year since publication (``cited_by / (now_year - year + 1)``,
   floor ``INFLUENCE_MIN_RATE``), so that recent impactful work surfaces; records without a year
   then have unknown influence.
4. Interleave. The first ``limit`` places alternate relevance and influence picks
   (relevance, influence, relevance, ...), skipping records already placed; a slot with no
   influence candidate left goes to the next relevance pick. The remaining gated records follow by relevance, then the
   records below the gate.

Ties keep the original round-robin order of the providers, so the result is stable. English
terms are lower-cased, accent-folded and reduced by a small plural/-ing/-ed stemmer; Hangul,
Han and kana terms match term by term inside one written word: the term occurs in it verbatim
(tolerating Korean particles attached to a stem) or at least two thirds of the term's character
pairs occur in it; pairs from different words never add up. No translation or synonym expansion is done.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

WEIGHTS = {"title_coverage": 2.0, "text_coverage": 1.5, "title_phrase": 0.75,
           "abstract_phrase": 0.5, "citation": 1.5, "rank_fusion": 1.0, "recency": 0.5}
ON_TOPIC_MIN_COVERAGE = 0.5
DISCRIMINATIVE_MIN_TERMS = 3       # the decisive-term rule applies to queries with at least this many terms
DISCRIMINATIVE_MIN_POOL = 10       # ... and to pools with at least this many records
DISCRIMINATIVE_MIN_DF = 3          # a decisive term must occur in at least this many records ...
DISCRIMINATIVE_MAX_SHARE = 0.5     # ... and in at most this share of the pool
DISCRIMINATIVE_MARGIN = 1.1        # ... with idf this much above the next-highest term
DISCRIMINATIVE_OVERRIDE = 0.85     # weighted coverage that excuses a missing decisive term
HANGUL_TERM_MIN_SHARE = 2 / 3      # share of a term's character pairs that must occur in one word
GENERIC_TERM_FACTOR = 0.4          # weight multiplier for words that name no particular topic
INFLUENCE_MIN_CITATIONS = 10
INFLUENCE_MIN_RATE = 2.0  # citations per year, used instead when recency applies
STRONG_TYPE_PENALTY = 2.0
MILD_TYPE_PENALTY = 0.8
UNCOVERED_PENALTY = 100.0
_RRF_K = 20.0
_GROUP_WEIGHT = {"classics": 0.5}

_STOPWORDS = frozenset("""
a an and are as at be been being but by can could did do does for from had has have how if in into is it its
may might more most not of on or our over should so such than that the their then there these they this those
to under up upon was we were what when where which while who whom why will with within without would you your
via per vs versus about between among using use used based towards toward through across against during
""".split())
_CJK = ("ᄀ-ᇿ぀-ヿ㄰-㆏㐀-䶿一-鿿가-힣豈-﫿")
_CJK_CHAR = re.compile(rf"[{_CJK}]")
_TOKEN = re.compile(rf"([{_CJK}]+)|([^\W_{_CJK}]+)")
_FIELD_PREFIX = re.compile(r"\b(?:all|ti|au|abs|co|jr|cat|rn|id|submittedDate):", re.IGNORECASE)
_QUOTED = re.compile(r'"([^"]{2,200})"')
_RECENT_CUES = frozenset({"recent", "recently", "latest", "current", "currently", "emerging",
                          "contemporary", "nowadays", "sota"})

# Provider-declared work types (Crossref, OpenAlex, Europe PMC, PubMed spelled alike after lowering).
_STRONG_TYPES = frozenset({
    "peer-review", "paratext", "erratum", "retraction", "component", "report-component", "figure",
    "table", "supplementary-material", "supplementary-materials", "supplemental-material",
    "grant", "peer review", "correction", "corrigendum", "published erratum",
})
_MILD_TYPES = frozenset({"editorial", "letter", "book-review", "book review", "news", "comment",
                         "reference-entry", "dataset", "software"})
_STRONG_TITLE = re.compile(
    r"^\W*(?:faculty opinions recommendation|f1000 ?(?:prime )?recommendation|"
    r"peer review (?:of|for|report)|review for\b|reviewer \d|decision letter\b|author response\b|"
    r"erratum\b|corrigendum\b|correction (?:to|for)\b|retraction (?:note|notice|of)\b|"
    r"publisher correction\b|expression of concern\b)", re.IGNORECASE)
_MILD_TITLE = re.compile(r"^\W*(?:book reviews?\b|review of the book\b|editorial\b|in this issue\b|"
                         r"letter to the editor\b|reply to\b|response to\b|comment on\b)",
                         re.IGNORECASE)
# Words in the query that mean the caller wants this kind of record.
_TYPE_CUES = {
    "peer-review": {"peer"}, "erratum": {"erratum", "errata", "correction", "corrections", "corrigendum"},
    "retraction": {"retraction", "retractions", "retracted"},
    "paratext": {"preface", "foreword", "editorial", "editorials"},
    "editorial": {"editorial", "editorials"}, "letter": {"letter", "letters"},
    "book-review": {"book"}, "comment": {"comment", "commentary", "reply"},
    "dataset": {"dataset", "datasets", "data"}, "software": {"software", "code", "package", "toolkit"},
}

# Words that name no particular topic: in a pool already retrieved for the query they can look rare
# ("systems" in a mindfulness pool) and so would be over-weighted by idf alone. They keep a reduced
# weight (``GENERIC_TERM_FACTOR``) and never serve as the decisive term. Compared after stemming.
_GENERIC_WORDS = """
effect effects effectiveness size sizes system systems model models modeling modelling analysis analyses
trial trials study studies research review approach approaches method methods methodology impact role
roles factor factors evidence evaluation assessment performance development application applications
framework case cases data outcome outcomes relationship relationships influence difference differences
comparison overview investigation understanding level levels process
""".split()
_GENERIC_HANGUL = """
연구 효과 영향 분석 원인 감소 증가 논쟁 표현 한국어 방안 방법 관계 요인 사례 실태 현황 고찰 비교 평가
개발 활용 변화 문제 과제 역할 대한 관한 중심 탐색 검토 특성 양상
""".split()

GENERIC_TITLES = frozenset({
    "introduction", "editorial", "preface", "foreword", "afterword", "abstract", "abstracts",
    "book review", "book reviews", "review", "reviews", "erratum", "correction", "corrigendum",
    "comment", "comments", "reply", "response", "commentary", "letter", "letters",
    "letter to the editor", "in memoriam", "obituary", "contents", "table of contents", "index",
    "front matter", "back matter", "cover", "title page", "special issue", "announcement",
    "announcements", "notes", "news", "overview", "conclusion", "conclusions", "summary",
    "acknowledgements", "acknowledgments", "references", "bibliography", "discussion",
    "panel discussion", "guest editorial", "editors note", "editors introduction",
    "issue information", "masthead", "advertisement", "untitled", "notes on contributors",
    "reviewers", "list of reviewers", "peer review", "research article", "original article",
})


def fold(text: str) -> str:
    """Lower-case and strip Latin accents without decomposing Hangul or other scripts."""
    out = []
    for char in unicodedata.normalize("NFKC", text).casefold():
        code = ord(char)
        if code < 0x250 or 0x1E00 <= code <= 0x1EFF:
            decomposed = unicodedata.normalize("NFD", char)
            char = "".join(c for c in decomposed if not unicodedata.combining(c))
        out.append(char)
    return "".join(out)


def is_cjk(char: str) -> bool:
    return bool(_CJK_CHAR.match(char))


def stem(word: str) -> str:
    """A small, deterministic English plural/-ing/-ed reducer; consistent, not linguistically exact."""
    if len(word) <= 3 or not word.isascii() or word.isdigit():
        return word
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("sses"):
        word = word[:-2]
    elif word.endswith("ing") and len(word) > 5:
        word = _undouble(word[:-3])
    elif word.endswith("ed") and len(word) > 4 and not word.endswith("eed"):
        word = _undouble(word[:-2])
    elif word.endswith("es") and len(word) > 4 and (word[-3] in "sxz" or word[-4:-2] in ("ch", "sh")):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 3:
        word = word[:-1]
    if word.endswith("e") and len(word) > 4:
        word = word[:-1]
    return word


def _undouble(base: str) -> str:
    if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
        return base[:-1]
    return base


_GENERIC_TERMS = frozenset(("w", stem(word)) for word in _GENERIC_WORDS) | frozenset(
    ("c", word) for word in _GENERIC_HANGUL)


def _pairs(run: str) -> frozenset[str]:
    return frozenset(run[i:i + 2] for i in range(len(run) - 1)) or frozenset({run})


class _Text:
    """Pre-tokenized text: ordered stems (stopwords removed) plus CJK character pairs."""

    __slots__ = ("stems", "stemset", "pairs", "adjacent", "flat", "empty", "runs", "run_pairs")

    def __init__(self, text: str):
        self.stems: list[str] = []
        pair_set: set[str] = set()
        runs: list[str] = []
        for cjk, word in _TOKEN.findall(fold(text or "")):
            if cjk:
                pair_set.update(_pairs(cjk))
                runs.append(cjk)
            elif word not in _STOPWORDS:
                self.stems.append(stem(word))
        self.stemset = frozenset(self.stems)
        self.pairs = frozenset(pair_set)
        self.adjacent = frozenset(zip(self.stems, self.stems[1:]))
        self.flat = "".join(runs)  # CJK runs without spaces, for adjacency of spaced Korean terms
        self.runs = tuple(dict.fromkeys(runs))  # distinct written words, in order of first use
        self.run_pairs = tuple(_pairs(run) for run in self.runs)
        self.empty = not (self.stems or pair_set)


class Query:
    """Significant query terms, adjacent term pairs and quoted phrases."""

    def __init__(self, text: str):
        text = _FIELD_PREFIX.sub(" ", text or "")
        self.phrases: list[list[str]] = []
        for quoted in _QUOTED.findall(text):
            stems = _Text(quoted).stems
            if len(stems) >= 2:
                self.phrases.append(stems)
        self.terms: list[tuple[str, str]] = []  # (kind, value): ("w", stem) or ("c", cjk run)
        self.raw_words: set[str] = set()
        seen: set[tuple[str, str]] = set()
        for cjk, word in _TOKEN.findall(fold(text)):
            if cjk:
                item = ("c", cjk)
            elif word in {"and", "or", "not"} or word in _STOPWORDS:
                continue
            else:
                self.raw_words.add(word)
                item = ("w", stem(word))
            if item not in seen:
                seen.add(item)
                self.terms.append(item)
        if len(self.terms) > 1:  # single CJK characters are too ambiguous unless alone
            self.terms = [t for t in self.terms if not (t[0] == "c" and len(t[1]) < 2)] or self.terms
        self.stems = [value for kind, value in self.terms if kind == "w"]
        # Neighbouring terms of the same script: adjacency is only judged between like terms.
        self.pair_terms = [(left[0], left[1], right[1]) for left, right in zip(self.terms, self.terms[1:])
                           if left[0] == right[0]]
        self.wants_recent = bool(self.raw_words & _RECENT_CUES)

    def matches(self, *texts: _Text) -> list[bool]:
        """Per query term: does it occur in any given text? (CJK terms: within one written word.)"""
        return [any(_term_in(kind, value, text) for text in texts) for kind, value in self.terms]

    def coverage(self, *texts: _Text, weights: list[float] | None = None) -> float:
        """Weighted share of query terms found in any given text (uniform weights by default)."""
        if not self.terms:
            return 0.0
        return weighted_share(self.matches(*texts), weights or [1.0 / len(self.terms)] * len(self.terms))

    def phrase(self, text: _Text) -> float:
        if self.phrases:
            hits = sum(1 for phrase in self.phrases if _contains(text.stems, phrase))
            return hits / len(self.phrases)
        if not self.pair_terms:
            return 0.0
        hits = sum(1 for kind, a, b in self.pair_terms
                   if ((a, b) in text.adjacent if kind == "w" else (a + b) in text.flat))
        return hits / len(self.pair_terms)

    def wants_type(self, kind: str) -> bool:
        return bool(self.raw_words & _TYPE_CUES.get(kind, set()))


def _term_in(kind: str, value: str, text: _Text) -> bool:
    if kind == "w":
        return value in text.stemset
    needed = _pairs(value)
    if len(needed) == 1:  # a two-character term (or a lone character) must occur verbatim in a word
        return any(value in run for run in text.runs)
    enough = math.ceil(len(needed) * HANGUL_TERM_MIN_SHARE - 1e-9)
    return any(value in run or len(needed & pairs) >= enough
               for run, pairs in zip(text.runs, text.run_pairs))


def weighted_share(flags: list[bool], weights: list[float]) -> float:
    return sum(weight for flag, weight in zip(flags, weights) if flag)


def term_weights(document_frequency: list[int], pool: int, generic: list[bool] | None = None) -> list[float]:
    """Normalized, smoothed IDF weights (sum 1) for query terms with the given pool document frequencies.

    ``idf = log((pool + 1) / (df + 0.5))``; terms with ``df == 0`` weigh nothing; the result is shrunk
    toward uniform by ``pool / (pool + 10)`` so that tiny pools do not produce extreme weights. Terms
    flagged ``generic`` keep ``GENERIC_TERM_FACTOR`` of their weight before the weights are renormalized.
    """
    count = len(document_frequency)
    generic = generic or [False] * count
    present = [i for i, df in enumerate(document_frequency) if df > 0]
    if not present or pool <= 0:
        return [1.0 / count] * count if count else []
    idf = {i: math.log((pool + 1) / (document_frequency[i] + 0.5)) for i in present}
    total = sum(idf.values())
    lam = pool / (pool + 10.0)
    raw = [(lam * idf[i] / total + (1.0 - lam) / len(present)) * (GENERIC_TERM_FACTOR if generic[i] else 1.0)
           if i in idf else 0.0 for i in range(count)]
    scale = sum(raw)
    return [value / scale for value in raw]


def decisive_term(document_frequency: list[int], pool: int, generic: list[bool] | None = None) -> int | None:
    """Index of the pool's decisive query term, or ``None`` when no single term stands out.

    Eligible terms occur in ``DISCRIMINATIVE_MIN_DF`` records or more (a term seen once or twice may be
    noise) and in at most ``DISCRIMINATIVE_MAX_SHARE`` of the pool. The eligible term with the highest
    idf (earliest in the query on a tie) is decisive when its idf exceeds every other eligible term's
    by ``DISCRIMINATIVE_MARGIN``; otherwise no term is singled out. Generic words are never eligible.
    """
    if len(document_frequency) < DISCRIMINATIVE_MIN_TERMS or pool < DISCRIMINATIVE_MIN_POOL:
        return None
    generic = generic or [False] * len(document_frequency)
    eligible = [(math.log((pool + 1) / (df + 0.5)), i) for i, df in enumerate(document_frequency)
                if DISCRIMINATIVE_MIN_DF <= df <= pool * DISCRIMINATIVE_MAX_SHARE and not generic[i]]
    if not eligible:
        return None
    eligible.sort(key=lambda item: (-round(item[0], 9), item[1]))
    if len(eligible) > 1 and eligible[0][0] < eligible[1][0] * DISCRIMINATIVE_MARGIN:
        return None
    return eligible[0][1]


def _contains(sequence: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return any(sequence[i:i + n] == phrase for i in range(len(sequence) - n + 1))


def type_penalty(record: Mapping[str, Any], query: Query) -> float:
    """Penalty for provider-declared non-article records, unless the query asks for that kind."""
    kinds = {str(t).lower() for t in (record.get("work_types") or [record.get("work_type")]) if t}
    title = str(record.get("title") or "")
    penalty = 0.0
    for kind in kinds:
        if kind in _STRONG_TYPES and not query.wants_type(kind):
            penalty = max(penalty, STRONG_TYPE_PENALTY)
        elif kind in _MILD_TYPES and not query.wants_type(kind):
            penalty = max(penalty, MILD_TYPE_PENALTY)
    if _STRONG_TITLE.match(title) and not (query.raw_words & {"erratum", "errata", "correction",
                                                              "corrigendum", "retraction", "peer",
                                                              "recommendation", "opinions"}):
        penalty = max(penalty, STRONG_TYPE_PENALTY)
    elif _MILD_TITLE.match(title) and not (query.raw_words & {"book", "editorial", "letter", "reply",
                                                              "comment", "response"}):
        penalty = max(penalty, MILD_TYPE_PENALTY)
    return penalty


def _fusion(ranks: Mapping[str, int] | None) -> float:
    total = 0.0
    for name, rank in (ranks or {}).items():
        group = name.partition(":")[2]
        total += _GROUP_WEIGHT.get(group, 1.0) / (_RRF_K + rank)
    return total


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)
    return None


def score_records(records: list[dict], query: str, *, year_from: int | None = None,
                  now_year: int | None = None) -> list[dict]:
    """Return one entry per record in relevance order, on-topic (gated) records first.

    Entry: ``{"record", "score", "covered", "on_topic", "demoted", "signals"}``; ``signals``
    includes ``influence`` (0..1, or ``None`` when unknown or not a candidate). Records may carry
    internal ``_ranks`` (``{"source[:group]": 1-based provider rank}``) and ``_order`` (original
    interleaved position, used only to break ties). Inputs are not modified.
    """
    q = Query(query)
    known = [math.log1p(c) for c in (_number(r.get("cited_by")) for r in records) if c is not None]
    top = max(known, default=0.0)
    normalized = sorted(v / top for v in known) if top > 0 else []
    median = statistics.median(normalized) if normalized else 0.0
    fusions = [_fusion(record.get("_ranks")) for record in records]
    best_fusion = max(fusions, default=0.0) or 1.0
    use_recency = bool(year_from is not None or q.wants_recent) and now_year is not None
    titles = [_Text(record.get("title") or "") for record in records]
    abstracts = [_Text(record.get("abstract") or "") for record in records]
    title_hits = [q.matches(title) for title in titles]
    text_hits = [q.matches(title, abstract) for title, abstract in zip(titles, abstracts)]
    frequency = [sum(1 for hits in text_hits if hits[t]) for t in range(len(q.terms))]
    generic = [term in _GENERIC_TERMS for term in q.terms]
    weights = term_weights(frequency, len(records), generic) if q.terms else []
    decisive = decisive_term(frequency, len(records), generic)
    entries = []
    for index, record in enumerate(records):
        title, abstract = titles[index], abstracts[index]
        title_cov = weighted_share(title_hits[index], weights)
        text_cov = weighted_share(text_hits[index], weights)
        value = _number(record.get("cited_by"))
        citation = math.log1p(value) / top if value is not None and top > 0 else median
        year = record.get("year")
        year = year if isinstance(year, int) and not isinstance(year, bool) else None
        recency = max(0.0, 1.0 - max(0, now_year - year) / 10.0) if use_recency and year is not None else 0.0
        penalty = type_penalty(record, q)
        signals = {"title_coverage": title_cov, "text_coverage": text_cov,
                   "title_phrase": q.phrase(title), "abstract_phrase": q.phrase(abstract),
                   "citation": citation, "rank_fusion": fusions[index] / best_fusion,
                   "recency": recency}
        score = sum(WEIGHTS[name] * signals[name] for name in WEIGHTS) - penalty
        covered = text_cov > 0 or not q.terms
        on_topic = text_cov >= ON_TOPIC_MIN_COVERAGE - 1e-9 or not q.terms
        if on_topic and decisive is not None and not text_hits[index][decisive]:
            on_topic = text_cov >= DISCRIMINATIVE_OVERRIDE
        influence = None
        if value is not None and penalty == 0:
            if use_recency:
                if year is not None and value / max(1, now_year - year + 1) >= INFLUENCE_MIN_RATE:
                    influence = value / max(1, now_year - year + 1)
            elif value >= INFLUENCE_MIN_CITATIONS:
                influence = value
        entries.append({"record": record, "score": score, "covered": covered, "on_topic": on_topic,
                        "demoted": penalty > 0, "signals": signals, "_influence": influence,
                        "_order": record.get("_order", index)})
    rates = [math.log1p(e["_influence"]) for e in entries if e["_influence"] is not None]
    peak = max(rates, default=0.0)
    for entry in entries:
        raw = entry.pop("_influence")
        if raw is not None:
            # log-scaled citations, discounted to 60..100 % by how much of the query the title repeats,
            # so that a record which only mentions the topic in passing loses to one centred on it
            entry["signals"]["influence"] = ((math.log1p(raw) / peak if peak > 0 else 1.0)
                                             * (0.6 + 0.4 * entry["signals"]["title_coverage"]))
        else:
            entry["signals"]["influence"] = None
    entries.sort(key=lambda e: (not e["on_topic"], not e["covered"], -round(e["score"], 9), e["_order"]))
    for entry in entries:
        entry.pop("_order")
    return entries


def blend(entries: list[dict], limit: int) -> list[dict]:
    """Interleave relevance and influence picks for the first ``limit`` places.

    ``entries`` come from :func:`score_records` (relevance order, gated records first). Places
    alternate relevance, influence, relevance, ...; an influence slot with no candidate left goes
    to the next relevance pick. Remaining gated records follow by relevance, then the records
    below the gate. Each returned entry gets ``pick`` = ``"relevance"``, ``"influence"`` or ``"rest"``.
    """
    gated = [e for e in entries if e["on_topic"]]
    below = [e for e in entries if not e["on_topic"]]
    position = {id(e): i for i, e in enumerate(gated)}
    influential = sorted((e for e in gated if e["signals"]["influence"] is not None),
                         key=lambda e: (-round(e["signals"]["influence"], 9), position[id(e)]))
    placed: list[dict] = []
    seen: set[int] = set()
    by_relevance, by_influence = iter(gated), iter(influential)

    def take(source):
        for entry in source:
            if id(entry) not in seen:
                seen.add(id(entry))
                return entry
        return None

    for slot in range(min(max(limit, 0), len(gated))):
        entry = take(by_influence) if slot % 2 == 1 else None
        kind = "influence"
        if entry is None:
            entry, kind = take(by_relevance), "relevance"
        if entry is None:
            break
        entry["pick"] = kind
        placed.append(entry)
    for entry in gated:
        if id(entry) not in seen:
            seen.add(id(entry))
            entry["pick"] = "rest"
            placed.append(entry)
    for entry in below:
        entry["pick"] = "rest"
    return placed + below


def rank_records(records: list[dict], query: str, *, limit: int, year_from: int | None = None,
                 now_year: int | None = None) -> list[dict]:
    """Relevance scoring, on-topic gate and relevance/influence interleave in one call."""
    return blend(score_records(records, query, year_from=year_from, now_year=now_year), limit)


def describe_ranking(*, pool: int, merged: int, versions: int, demoted: int, uncovered: int,
                     recency: bool, classics: bool, below_gate: int = 0) -> str:
    """One line saying exactly what ranking did, for routing/summary output."""
    parts = ["blended: relevance + influential works (on-topic only); "
             f"fused up to {pool} candidates per source by title/abstract term coverage weighted by how rare "
             "each term is in the pool (stemmed; Hangul matched per word), phrase, citations (log), "
             "cross-source agreement; a record lacking the pool's decisive term stays below the gate; "
             "the top places alternate relevance and most-cited on-topic picks"]
    if recency:
        parts.append("influence = citations per year; small recency term")
    if classics:
        parts.append("plus OpenAlex most-cited matches")
    done = []
    if merged:
        done.append(f"merged {merged} duplicate record(s)" + (f" ({versions} preprint/version)" if versions else ""))
    if demoted:
        done.append(f"demoted {demoted} non-article record(s)")
    if below_gate > uncovered:
        done.append(f"placed {below_gate - uncovered} record(s) matching under half the weighted query "
                    "terms or missing the decisive one below on-topic ones")
    if uncovered:
        done.append(f"placed {uncovered} record(s) with no query-term match last")
    return "; ".join(parts) + (". " + "; ".join(done) + "." if done else ".")


# ---------------------------------------------------------------- compact projection

_ID_FIELDS = ("pmid", "pmcid", "arxiv", "openalex")
_FORMAT_ORDER = {"jats_xml": 0, "xml": 1, "pdf": 2, "html": 3, "landing-page": 4}
_ARTICLE_TYPES = {"journal-article", "article", "journal article", "research-article", None, ""}
_SNIPPET = 300
_SNIPPET_CJK = 140  # CJK text costs about one token per character, so its snippet is shorter


def estimate_tokens(value: Any) -> int:
    """Rough token estimate: CJK about one token per character, everything else about four characters."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    cjk = sum(1 for ch in text if is_cjk(ch))
    return cjk + math.ceil((len(text) - cjk) / 4)


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit * 0.6 else cut).rstrip(" ,;:.") + "…"


def best_fulltext(record: Mapping[str, Any]) -> tuple[dict | None, int]:
    """The most readable candidate (open first, then structured before PDF before landing page) and the others."""
    candidates = [c for c in record.get("fulltext_urls") or [] if isinstance(c, dict) and c.get("url")]
    if not candidates:
        return None, 0
    ranked = sorted(enumerate(candidates), key=lambda item: (
        item[1].get("access") != "open", _FORMAT_ORDER.get(item[1].get("format"), 5), item[0]))
    return ranked[0][1], len(candidates) - 1


def compact_record(record: Mapping[str, Any]) -> dict:
    authors = [a for a in record.get("authors") or [] if isinstance(a, str)]
    out: dict[str, Any] = {"title": _clip(record.get("title") or "", 300)}
    if authors:
        text = "; ".join(authors[:3])
        out["authors"] = text + (" et al." if len(authors) > 3 or record.get("authors_truncated") else "")
    if record.get("year"):
        out["year"] = record["year"]
    venue = record.get("venue") or record.get("journal")
    if venue:
        out["venue"] = _clip(venue, 120)
    work_type = record.get("work_type")
    if work_type not in _ARTICLE_TYPES:
        out["type"] = work_type
    ids = record.get("identifiers") or {}
    if record.get("doi"):
        out["doi"] = record["doi"]
    for kind in _ID_FIELDS:
        if ids.get(kind):
            out[kind] = ids[kind]
    if not (out.get("doi") or any(k in out for k in _ID_FIELDS)) and record.get("landing_url"):
        out["url"] = record["landing_url"]
    if isinstance(record.get("cited_by"), int) and not isinstance(record.get("cited_by"), bool):
        out["cited_by"] = record["cited_by"]
    if isinstance(record.get("open_access"), bool):
        out["open_access"] = record["open_access"]
    best, others = best_fulltext(record)
    if best:
        out["fulltext_url"] = best["url"]
        if others:
            out["fulltext_other"] = others
    versions = record.get("versions")
    if isinstance(versions, list) and len(versions) > 1:
        out["versions"] = len(versions)
    if any(isinstance(c, dict) and c.get("is_retracted") is True
           for c in record.get("publication_status_claims") or []):
        out["retracted"] = True
    abstract = record.get("abstract")
    if isinstance(abstract, str) and abstract.strip():
        cjk = sum(1 for ch in abstract[:_SNIPPET] if is_cjk(ch))
        out["abstract"] = _clip(abstract, _SNIPPET_CJK if cjk * 3 > min(len(abstract), _SNIPPET) else _SNIPPET)
    out["sources"] = list(record.get("sources") or [])
    return out


def _error_code(status: Mapping[str, Any]) -> str | None:
    details = status.get("details") if isinstance(status.get("details"), Mapping) else {}
    for value in (status.get("error_code"), details.get("code"), details.get("error_code")):
        if isinstance(value, str) and value:
            return value[:40]
    if status.get("status") in {"error", "unavailable"}:
        kind = status.get("error_type")
        return kind[:40] if isinstance(kind, str) and kind else "error"
    return None


def compact_result(result: Mapping[str, Any]) -> dict:
    """Decision-relevant projection of a full search result (about a quarter of its size)."""
    sources = []
    for status in result.get("sources") or []:
        row = {"source": status.get("source"), "status": status.get("status"),
               "count": status.get("accepted_count", status.get("result_count", 0))}
        code = _error_code(status)
        if code:
            row["error"] = code
        if status.get("status") in {"unconfigured", "not_configured"} and status.get("message"):
            row["hint"] = _clip(status["message"], 120)
        sources.append(row)
    routing = result.get("routing") or {}
    summary = " ".join(part for part in (str(routing.get("reason") or "").strip(),
                                         "Ranking: " + str(routing["ranking"]) if routing.get("ranking") else "")
                       if part)
    warnings = [_clip(w, 200) for w in (result.get("warnings") or [])[:8]]
    out = {"status": result.get("status"), "sources": sources, "warnings": warnings,
           "routing": _clip(summary, 700),
           "counts": {"returned": len(result.get("results") or []),
                      "candidates": result.get("candidate_count", 0),
                      "merged": result.get("deduplicated_count", 0),
                      "filtered": result.get("filtered_count", 0)},
           "results": [compact_record(r) for r in result.get("results") or []],
           "note": "Metadata only; full text has not been read. Use resolve_paper/read_paper on an identifier."}
    if len(result.get("warnings") or []) > 8:
        out["warnings_omitted"] = len(result["warnings"]) - 8
    return out


def tokens_of(items: Iterable[Any]) -> int:  # convenience for tests and diagnostics
    return sum(estimate_tokens(item) for item in items)
