"""Deterministic cross-source relevance ranking and compact projection for literature pools.

Pure functions: no network, no clock (callers pass ``now_year``), no model calls.
Providers each return their own relevance order. This module fuses them with
transparent, documented signals so that an off-topic top hit of one index does
not outrank an on-topic, widely cited work from another.

Final order is a blend of relevance and influence, restricted to on-topic records:

1. On-topic gate. A record passes when at least ``ON_TOPIC_MIN_COVERAGE`` (0.5) of the
   non-stopword query terms occur in its title or abstract. Records that fail the gate
   stay below every record that passes it (those matching no term at all come last).
2. Relevance order, best first (every signal in 0..1 before weighting)::

    score = 2.0 * title_coverage        share of query terms found in the title
          + 1.5 * text_coverage         share found in title or abstract
          + 0.75 * title_phrase         adjacent query-term pairs that are adjacent in the title
          + 0.5 * abstract_phrase       the same measure over the abstract
          + 0.5 * korean_literals       gated Hangul queries with all words accounted for (see below)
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
Han and kana terms match through overlapping character pairs, which tolerates Korean particles
attached to a stem. No translation or synonym expansion is done.

For plain Hangul queries, explicit topic denials are omitted from the index.
Ambiguous contrasts with a predicate can supply term hits but no phrase bonus.
Only after the gate, whole keywords and words from a supplied English title can
complete literal matches in title/abstract. Publication dates are not topic dates.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

from .query_language import literal_variants, query_tokens, quoted_literals
from .query_polarity import denied_spans

WEIGHTS = {"title_coverage": 2.0, "text_coverage": 1.5, "title_phrase": 0.75,
           "abstract_phrase": 0.5, "citation": 1.5, "rank_fusion": 1.0, "recency": 0.5}
ON_TOPIC_MIN_COVERAGE = 0.5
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
    if text.isascii():
        return text.lower()
    out = []
    for char in unicodedata.normalize("NFKC", text).casefold():
        code = ord(char)
        if 0x80 <= code < 0x250 or 0x1E00 <= code <= 0x1EFF:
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


def _pairs(run: str) -> frozenset[str]:
    return frozenset(run[i:i + 2] for i in range(len(run) - 1)) or frozenset({run})


_HANGUL = re.compile(r"[가-힣]{2,}")
_EXCLUSION = re.compile(r"[ \t]*(?:[이가][ \t]*(?P<contrast>아닌|아니라)|말고)(?!\w)")
_CLAUSE_BREAK = re.compile(r"[.。!?,;:：\r\n]")
_CONTRAST_LIMIT = 120
_PREDICATE = re.compile(
    r"(?<!\w)(?:[가-힣]+[이가만][ \t]+(?:[가-힣]+[ \t]+){0,2}[가-힣]+다$"
    r"|[가-힣]+[을를][ \t]+[가-힣]+(?:한|된|하는|되는)[ \t]+[가-힣])")
_SUBTITLE = re.compile(r"(?:[ \t]*[:：][ \t]*|[ \t]+[-–—][ \t]+)\S")
_YEAR_UNIT = re.compile(r"(?<!\d)(\d{3,4})[ \t]*(학년도|년)")
_YEAR_HEADING = re.compile(r"^(\d{3,4})[ \t]+([^\W\d_]{2,})(?!\w)")
_OPERATOR = re.compile(r"(?<!\w)[!-]|\b(?:no|not|or|without)\b", re.I)


def _plain_hangul(text: str) -> bool:
    return bool(_HANGUL.search(text) and not (_OPERATOR.search(text) or _FIELD_PREFIX.search(text)
                                             or _QUOTED.search(text) or quoted_literals(text)))


def _positive_index(text: str, *, query: bool = False) -> tuple[str, bool, str]:
    """Return the positive index, whether exclusions were seen and lexical-only mentions."""
    text = unicodedata.normalize("NFC", text).casefold()
    parts, start = [], 0
    mentions = []
    for left, right, kind in denied_spans(text):
        exclusion = _EXCLUSION.match(text, right)
        if not exclusion and (query or kind != "non_coverage"):
            continue
        if not query and exclusion and exclusion["contrast"] and kind == "sense_negation":
            # A predicate after the pivot can contrast findings within the same study.
            # Keep lexical mentions, but do not supply missing words from other metadata.
            tail = text[exclusion.end():exclusion.end() + _CONTRAST_LIMIT + 1]
            clause = _CLAUSE_BREAK.split(tail, 1)[0]
            if (len(clause) <= _CONTRAST_LIMIT and _PREDICATE.search(clause.strip())
                    and not denied_spans(clause)):
                mentions.append(text[left:right])
        parts.append(text[start:left])
        start = max(start, exclusion.end() if exclusion else right)
    return " ".join([*parts, text[start:]]).strip(), bool(parts), " ".join(mentions)


def _work_title(title: str, literal: str) -> bool:
    """Require an entire title or an explicit boundary before a subtitle."""
    title = " ".join(unicodedata.normalize("NFC", title).casefold().split())
    return title == literal or (title.startswith(literal) and bool(_SUBTITLE.match(title, len(literal))))


def _literal_support(terms: frozenset[str], title: str, abstract: str, record: Mapping,
                     denied: bool) -> bool:
    """A small completion bonus only. Never join fragments across fields or keywords."""
    if len(terms) < 2:
        return False
    matched = set()
    prefixes = tuple(terms)
    for field in (title, abstract):
        if not any(term in field for term in terms - matched):
            continue
        for word in set(query_tokens(field)):
            if not word.startswith(prefixes):
                continue
            matched.add(word)
            if _HANGUL.fullmatch(word):
                matched.update(literal_variants(word))
    missing = terms - matched
    if not missing:
        return True
    if denied or missing == terms or any(re.search(r"\d", term) for term in missing):
        return False
    english = record.get("title_english")
    if isinstance(english, str):
        english = unicodedata.normalize("NFC", english[:30000]).casefold()
        if not (_OPERATOR.search(english) or denied_spans(english)):
            matched.update(t for t in query_tokens(english) if t.isascii())
    keywords = record.get("keywords")
    if isinstance(keywords, list):
        for keyword in keywords[:15]:
            if isinstance(keyword, str) and len(keyword) <= 200:
                words = set(unicodedata.normalize("NFC", keyword).casefold().split())
                if words <= terms:
                    matched.update(words)
    return terms <= matched


class _Text:
    """Pre-tokenized text: ordered stems (stopwords removed) plus CJK character pairs."""

    __slots__ = ("stems", "stemset", "pairs", "adjacent", "flat", "empty")

    def __init__(self, text: str, *, years: frozenset[tuple[str, str]] = frozenset(),
                 topics: frozenset[str] = frozenset()):
        self.stems: list[str] = []
        pair_set: set[str] = set()
        runs: list[str] = []
        text = fold(text or "")
        # A year with a different unit in this field cannot supply the requested number.
        missing = set()
        if years:
            mentioned = _YEAR_UNIT.findall(text)
            present = years.intersection(mentioned)
            missing = {n for n, _ in years} - {n for n, _ in present}
            # Calendar headings may omit 년 before a query word. Never infer 학년도,
            # override an explicit unit, or use an isolated measurement as a year.
            heading = _YEAR_HEADING.match(text)
            if heading and topics:
                number, topic = heading.groups()
                variants = literal_variants(topic) if _HANGUL.fullmatch(topic) else (topic,)
                if ((number, "년") in years and not topics.isdisjoint(variants)
                        and not any(n == number for n, _ in mentioned)):
                    missing.discard(number)
        for cjk, word in _TOKEN.findall(text):
            if cjk:
                pair_set.update(_pairs(cjk))
                runs.append(cjk)
            elif word not in _STOPWORDS and word not in missing:
                self.stems.append(stem(word))
        self.stemset = frozenset(self.stems)
        self.pairs = frozenset(pair_set)
        self.adjacent = frozenset(zip(self.stems, self.stems[1:]))
        self.flat = "".join(runs)  # CJK runs without spaces, for adjacency of spaced Korean terms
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

    def coverage(self, *texts: _Text) -> float:
        """Fraction of query terms found in any given text (CJK terms: character-pair overlap)."""
        if not self.terms:
            return 0.0
        total = 0.0
        for kind, value in self.terms:
            if kind == "w":
                total += 1.0 if any(value in text.stemset for text in texts) else 0.0
            else:
                needed = _pairs(value)
                best = max((len(needed & text.pairs) / len(needed) for text in texts), default=0.0)
                total += best if best >= 0.6 else 0.0
        return total / len(self.terms)

    def phrase(self, text: _Text, *, original: Query | None = None) -> float:
        if self.phrases:
            hits = sum(1 for phrase in self.phrases if _contains(text.stems, phrase))
            return hits / len(self.phrases)
        original = original or self
        if not self.pair_terms or not original.pair_terms:
            return 0.0
        # Removing an exclusion cannot turn a partial title into the whole requested phrase.
        pairs = self.pair_terms
        if original is not self:
            pairs = set(pairs).intersection(original.pair_terms)
        hits = sum(1 for kind, a, b in pairs
                   if ((a, b) in text.adjacent if kind == "w" else (a + b) in text.flat))
        return hits / len(original.pair_terms)

    def wants_type(self, kind: str) -> bool:
        return bool(self.raw_words & _TYPE_CUES.get(kind, set()))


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
    terms, years = frozenset(), frozenset()
    literal, title_query = "", None
    indexed_query = query
    if _plain_hangul(query):
        positive, excluded, _ = _positive_index(query, query=True)
        if positive:
            indexed_query = positive
            terms = frozenset(query_tokens(positive)) - _STOPWORDS
            years = frozenset(_YEAR_UNIT.findall(positive))
            if excluded:
                literal = " ".join(unicodedata.normalize("NFC", query).casefold().split())
                title_query = Query(query)
    q = Query(indexed_query)
    known = [math.log1p(c) for c in (_number(r.get("cited_by")) for r in records) if c is not None]
    top = max(known, default=0.0)
    normalized = sorted(v / top for v in known) if top > 0 else []
    median = statistics.median(normalized) if normalized else 0.0
    fusions = [_fusion(record.get("_ranks")) for record in records]
    best_fusion = max(fusions, default=0.0) or 1.0
    use_recency = bool(year_from is not None or q.wants_recent) and now_year is not None
    entries = []
    for index, record in enumerate(records):
        name, summary = record.get("title") or "", record.get("abstract") or ""
        title_mentions = abstract_mentions = ""
        phrase_query = q
        if terms:
            # A literal work title never changes the query applied to its neighbours.
            if title_query is not None and _work_title(name, literal):
                phrase_query = title_query
                title_denied = False
            elif name == indexed_query:
                title_denied = False
            else:
                name, title_denied, title_mentions = _positive_index(name)
            summary, abstract_denied, abstract_mentions = _positive_index(summary)
        title = _Text(name, years=years, topics=terms)
        abstract = _Text(summary, years=years, topics=terms)
        mentions = [_Text(title_mentions, years=years)] if title_mentions else []
        title_cov = q.coverage(title, *mentions)
        if abstract_mentions:
            mentions.append(_Text(abstract_mentions, years=years))
        text_cov = q.coverage(title, abstract, *mentions)
        value = _number(record.get("cited_by"))
        citation = math.log1p(value) / top if value is not None and top > 0 else median
        year = record.get("year")
        year = year if isinstance(year, int) and not isinstance(year, bool) else None
        recency = max(0.0, 1.0 - max(0, now_year - year) / 10.0) if use_recency and year is not None else 0.0
        penalty = type_penalty(record, q)
        signals = {"title_coverage": title_cov, "text_coverage": text_cov,
                   "title_phrase": phrase_query.phrase(title, original=title_query),
                   "abstract_phrase": q.phrase(abstract, original=title_query),
                   "citation": citation, "rank_fusion": fusions[index] / best_fusion,
                   "recency": recency}
        score = sum(WEIGHTS[name] * signals[name] for name in WEIGHTS) - penalty
        covered = text_cov > 0 or not q.terms
        on_topic = text_cov >= ON_TOPIC_MIN_COVERAGE or not q.terms
        if terms and on_topic:
            signals["korean_literals"] = float(_literal_support(
                terms, name, summary, record, title_denied or abstract_denied))
            # At most one abstract phrase's worth. No additional provider or citation weight.
            score += WEIGHTS["abstract_phrase"] * signals["korean_literals"]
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


def lexical_match(entry: Mapping[str, Any], *, scorable: bool = True) -> dict:
    """Expose the existing ranking gate, without asserting semantic relevance."""
    coverage = entry["signals"]["text_coverage"]
    return {"status": ("unscorable" if not scorable else "none" if not entry["covered"]
                       else "low" if not entry["on_topic"] else "above_gate"),
            "coverage": round(coverage, 3)}


def match_diagnostics(records: list[dict], query: str, limit: int) -> dict:
    """Summarize lexical candidate shortages separately from provider health."""
    scorable = bool(Query(query).terms)
    above = sum(r["lexical_match"]["status"] == "above_gate" for r in records)
    result = {
        "status": "unscorable" if not scorable else "limited" if above < limit else "available",
        "above_gate_count": above,
        "below_gate_count": sum(r["lexical_match"]["status"] in {"low", "none"} for r in records),
        "note": ("Title/abstract lexical overlap only, not semantic relevance. "
                 "Low/no-match candidates need checking; do not treat them as direct evidence.")}
    if _plain_hangul(query):
        result["note"] += (" Ranking may use supplied English titles and keywords above the gate. "
                           "It checks explicit year units and discounts detected topic exclusions.")
    if any(char.isalpha() and not char.isascii() for char in query):
        result["language_guidance"] = (
            "Search the original language and English separately and compare results; no automatic translation.")
    return result


def describe_ranking(*, pool: int, merged: int, versions: int, demoted: int, uncovered: int,
                     recency: bool, classics: bool, below_gate: int = 0) -> str:
    """One line saying exactly what ranking did, for routing/summary output."""
    parts = ["blended: relevance + influential works (on-topic only); "
             f"fused up to {pool} candidates per source by title/abstract term coverage (stemmed; Hangul by "
             "character pairs), phrase, citations (log), cross-source agreement; "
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
        done.append(f"placed {below_gate - uncovered} record(s) matching under half the query terms "
                    "below on-topic ones")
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
    if isinstance(record.get("lexical_match"), Mapping):
        out["lexical_match"] = dict(record["lexical_match"])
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
        for key in ("attempted", "configured", "elapsed_seconds", "cache_state"):
            if key in status:
                row[key] = status[key]
        details = status.get("details") if isinstance(status.get("details"), Mapping) else {}
        if not details:
            details = next((e for e in status.get("errors") or [] if isinstance(e, Mapping)
                            and e.get("code") == code), {})
        for key in ("retry_after_seconds", "retryable"):
            if key in status or key in details:
                row[key] = status.get(key, details.get(key))
        diagnostic = status.get("query_diagnostics")
        if isinstance(diagnostic, Mapping):
            row["query_diagnostics"] = {key: diagnostic[key] for key in
                                        ("status", "followup_skipped") if key in diagnostic}
            if diagnostic.get("reason"):
                row["query_diagnostics"]["reason"] = _clip(diagnostic["reason"], 80)
            ignored = diagnostic.get("ignored_terms") or []
            if ignored:
                row["query_diagnostics"]["ignored_terms"] = [_clip(t, 60) for t in ignored[:6]]
                if len(ignored) > 6:
                    row["query_diagnostics"]["ignored_terms_omitted"] = len(ignored) - 6
        sources.append(row)
    routing = result.get("routing") or {}
    summary = " ".join(part for part in (str(routing.get("reason") or "").strip(),
                                         "Ranking: " + str(routing["ranking"]) if routing.get("ranking") else "")
                       if part)
    warnings = [_clip(w, 180) for w in (result.get("warnings") or [])[:8]]
    out = {"status": result.get("status"), "sources": sources, "warnings": warnings,
           "routing": _clip(summary, 700),
           "counts": {"returned": len(result.get("results") or []),
                      "candidates": result.get("candidate_count", 0),
                      "merged": result.get("deduplicated_count", 0),
                      "filtered": result.get("filtered_count", 0)},
           "results": [compact_record(r) for r in result.get("results") or []],
           "note": "Metadata only; full text has not been read. Use resolve_paper/read_paper on an identifier."}
    if result.get("match_diagnostics"):
        out["match_diagnostics"] = result["match_diagnostics"]
    if len(result.get("warnings") or []) > 8:
        out["warnings_omitted"] = len(result["warnings"]) - 8
    return out


def tokens_of(items: Iterable[Any]) -> int:  # convenience for tests and diagnostics
    return sum(estimate_tokens(item) for item in items)
