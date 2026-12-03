"""Deterministic cross-source relevance ranking and compact projection for literature pools.

Pure functions: no network, no clock (callers pass ``now_year``), no model calls.
Providers each return their own relevance order. This module fuses them with
transparent, documented signals so that an off-topic top hit of one index does
not outrank an on-topic, widely cited work from another.

Score (higher is better), every signal in 0..1 before weighting::

    score = 3.0 * title_coverage        share of query terms found in the title
          + 1.2 * text_coverage         share found in title or abstract
          + 1.5 * title_phrase          adjacent query-term pairs that are adjacent in the title
          + 0.5 * abstract_phrase       the same measure over the abstract
          + 1.2 * citation_prior        log(1 + cited_by) / log(1 + pool maximum); missing = pool median
          + 1.0 * rank_fusion           reciprocal-rank fusion of provider ranks / best value in the pool
          + 0.5 * recency               only when year_from is set or the query asks for recent work
          - type_penalty                2.0 peer-review/paratext/erratum/component-like, 0.8 editorial/letter/book review

Records that match no query term in title or abstract sort below every record
that matches at least one. Ties keep the original round-robin order of the
providers, so the result is stable. English terms are lower-cased,
accent-folded and reduced by a small plural/-ing/-ed stemmer; Hangul, Han and
kana terms match through overlapping character pairs, which tolerates Korean
particles attached to a stem. No translation or synonym expansion is done.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any

WEIGHTS = {"title_coverage": 3.0, "text_coverage": 1.2, "title_phrase": 1.5,
           "abstract_phrase": 0.5, "citation": 1.2, "rank_fusion": 1.0, "recency": 0.5}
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


def _pairs(run: str) -> frozenset[str]:
    return frozenset(run[i:i + 2] for i in range(len(run) - 1)) or frozenset({run})


class _Text:
    """Pre-tokenized text: ordered stems (stopwords removed) plus CJK character pairs."""

    __slots__ = ("stems", "stemset", "pairs", "adjacent", "flat", "empty")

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


def score_records(records: list[dict], query: str, *, year_from: int | None = None,
                  now_year: int | None = None) -> list[dict]:
    """Return one ``{"record", "score", "covered", "signals"}`` entry per record, best first.

    Records may carry internal ``_ranks`` (``{"source[:group]": 1-based provider rank}``) and
    ``_order`` (original interleaved position, used only to break ties). Inputs are not modified.
    """
    q = Query(query)
    cited = [record.get("cited_by") for record in records]
    known = [math.log1p(c) for c in cited if isinstance(c, (int, float)) and not isinstance(c, bool) and c >= 0]
    top = max(known, default=0.0)
    normalized = sorted(v / top for v in known) if top > 0 else []
    median = statistics.median(normalized) if normalized else 0.0
    fusions = [_fusion(record.get("_ranks")) for record in records]
    best_fusion = max(fusions, default=0.0) or 1.0
    use_recency = bool(year_from is not None or q.wants_recent) and now_year is not None
    entries = []
    for index, record in enumerate(records):
        title, abstract = _Text(record.get("title") or ""), _Text(record.get("abstract") or "")
        title_cov = q.coverage(title)
        text_cov = q.coverage(title, abstract)
        value = record.get("cited_by")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 and top > 0:
            citation = math.log1p(value) / top
        else:
            citation = median
        year = record.get("year")
        recency = 0.0
        if use_recency and isinstance(year, int) and not isinstance(year, bool):
            recency = max(0.0, 1.0 - max(0, now_year - year) / 10.0)
        signals = {"title_coverage": title_cov, "text_coverage": text_cov,
                   "title_phrase": q.phrase(title), "abstract_phrase": q.phrase(abstract),
                   "citation": citation, "rank_fusion": fusions[index] / best_fusion,
                   "recency": recency}
        score = sum(WEIGHTS[name] * signals[name] for name in WEIGHTS) - type_penalty(record, q)
        covered = text_cov > 0 or not q.terms
        entries.append({"record": record, "score": score, "covered": covered, "signals": signals,
                        "_order": record.get("_order", index)})
    entries.sort(key=lambda e: (not e["covered"], -round(e["score"], 9), e["_order"]))
    for entry in entries:
        entry.pop("_order")
    return entries


def describe_ranking(*, pool: int, merged: int, versions: int, demoted: int, uncovered: int,
                     recency: bool, classics: bool) -> str:
    """One line saying exactly what ranking did, for routing/summary output."""
    parts = [f"fused up to {pool} candidates per source by title/abstract term coverage (stemmed; Hangul by "
             "character pairs), phrase, citations (log), cross-source agreement"]
    if recency:
        parts.append("small recency term")
    if classics:
        parts.append("plus OpenAlex most-cited matches")
    done = []
    if merged:
        done.append(f"merged {merged} duplicate record(s)" + (f" ({versions} preprint/version)" if versions else ""))
    if demoted:
        done.append(f"demoted {demoted} non-article record(s)")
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
