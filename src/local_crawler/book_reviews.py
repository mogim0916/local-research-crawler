"""Book-review signals for scholarly metadata (v0.4 W3-3). Annotation only; nothing is removed.

Indexes often give a review the reviewed book's title, list the book's author as a co-author
and attach large citation counts (OpenAlex 2026-12-04: Reid's review of *Imagined Communities*
in Pacific Affairs, typed "article", 6,628 citations). Each record gets ``likely_book_review``
and the ``review_signals`` that support it:

strong signals
  ``provider_type``           a provider declares a book review (OpenAlex ``book-review``);
                              enough on its own
  ``title_marker``            "Book Review", "Review:", "Review of", "[Review of ...]", 書評, 서평
  ``same_title_book``         a book or declared book review in the same pool has the same title
                              and a different first author
  ``same_title_elsewhere``    two or more other records in the pool share the title (20+
                              characters), each with a different first author: one book reviewed
                              by several journals
  ``bibliographic_abstract``  the abstract starts with "Review of"/"Reviewed by", or opens with a
                              citation line (two of: pages "Pp. 160", price, ISBN, binding)
weak signals
  ``short_journal_item``      a journal item spanning 1-6 pages
  ``no_abstract``             no abstract

A record is flagged with ``provider_type`` alone, or with two or more signals of which at least one
is strong, so a short letter without an abstract (two weak signals) is not flagged. Titles are
compared exactly after case and punctuation folding, not by similarity: a 0.9 similarity would
pair "The re-making of the English working class?" (a 25-page article) with Thompson's book.
Book-type records are never flagged. Metadata only: the text has not been read.
"""

from __future__ import annotations

import re
import unicodedata

_REVIEW_TYPES = frozenset({"book-review", "book review", "review-of-book"})
_BOOK_TYPES = frozenset({"book", "monograph", "edited-book", "reference-book", "book-set"})
_JOURNAL_TYPES = frozenset({"journal-article", "article", "journal article"})
_TITLE_MARKER = re.compile(
    r"^\W*(?:book\s+reviews?\b|reviews?\s*[:：]|review\s+of\b|reviewed\s+works?\b)"
    r"|\[\s*review\s+of\b|書評|书评|서평", re.IGNORECASE)
_ABSTRACT_MARKER = re.compile(r"^\W*(?:review(?:ed)?\s+(?:of|work)\b|reviewed\s+by\b)", re.IGNORECASE)
_CITATION_PARTS = (
    re.compile(r"\bpp?\.\s*(?:[ivxlcdm]+\s*[,+]\s*)?\d+|\b\d+\s*pp\b", re.IGNORECASE),
    re.compile(r"[$£€¥]\s?\d|\b(?:USD|GBP|EUR)\s?\d", re.IGNORECASE),
    re.compile(r"\bISBN\b", re.IGNORECASE),
    re.compile(r"\b(?:hardcover|hardback|paperback|cloth)\b", re.IGNORECASE),
)
_STRONG = ("provider_type", "title_marker", "same_title_book", "same_title_elsewhere",
           "bibliographic_abstract")
_PAGES = re.compile(r"^\s*(\d{1,6})\s*(?:[-–—]\s*(\d{1,6}))?\s*$")
_MIN_BOOK_KEY = 12
_MIN_REPEAT_KEY = 20


def _key(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = "".join(" " if unicodedata.category(ch)[0] in {"P", "Z", "S"} else ch for ch in text)
    return " ".join(text.split())


def _family(name: str) -> str:
    family = name.split(",", 1)[0] if "," in name else name
    tokens = _key(family).split()
    return tokens[-1] if tokens else ""


def _first_family(record: dict) -> str:
    authors = [a for a in record.get("authors") or [] if isinstance(a, str)]
    return _family(authors[0]) if authors else ""


def _types(record: dict) -> set[str]:
    return {str(t).lower() for t in (record.get("work_types") or [record.get("work_type")]) if t}


def page_span(value) -> int | None:
    """Number of pages in "680-685" or "12" (None for e-numbers, Roman numerals or nonsense)."""
    if not isinstance(value, str):
        return None
    match = _PAGES.match(value)
    if not match:
        return None
    first = int(match.group(1))
    last = int(match.group(2)) if match.group(2) else first
    return last - first + 1 if first >= 1 and last >= first else None


def _citation_abstract(abstract: str) -> bool:
    head = " ".join(abstract.split())[:240]
    if _ABSTRACT_MARKER.match(head):
        return True
    return sum(1 for pattern in _CITATION_PARTS if pattern.search(head)) >= 2


def review_signals(record: dict, pool: list[tuple[str, str, bool, int]]) -> list[str]:
    """Signals for one record.

    ``pool`` holds (title key, first-author family, is a book or declared review, id) of every record.
    """
    kinds = _types(record)
    if kinds & _BOOK_TYPES:
        return []
    signals = []
    if kinds & _REVIEW_TYPES:
        signals.append("provider_type")
    title = str(record.get("title") or "")
    if _TITLE_MARKER.search(title):
        signals.append("title_marker")
    family = _first_family(record)
    keys = {key for key in (_key(title), _key(_TITLE_MARKER.sub(" ", title))) if key}
    others = [(other_family, anchor, key) for key, other_family, anchor, ident in pool
              if ident != id(record) and key in keys and other_family and other_family != family]
    if family and any(anchor and len(key) >= _MIN_BOOK_KEY for _, anchor, key in others):
        signals.append("same_title_book")
    if family and len({f for f, _, key in others if len(key) >= _MIN_REPEAT_KEY}) >= 2:
        signals.append("same_title_elsewhere")
    abstract = record.get("abstract")
    abstract = abstract.strip() if isinstance(abstract, str) else ""
    if abstract and _citation_abstract(abstract):
        signals.append("bibliographic_abstract")
    span = page_span(record.get("page_range"))
    if span is not None and span <= 6 and (kinds & _JOURNAL_TYPES or (not kinds and record.get("venue"))):
        signals.append("short_journal_item")
    if not abstract:
        signals.append("no_abstract")
    return signals


def is_likely(signals: list[str]) -> bool:
    return "provider_type" in signals or (len(signals) >= 2 and any(s in _STRONG for s in signals))


def annotate_book_reviews(records: list[dict]) -> int:
    """Set ``likely_book_review`` and ``review_signals`` on every record; return how many are flagged.

    Recomputes from the record's current fields, so it can run again after records are merged.
    """
    pool = [(_key(_TITLE_MARKER.sub(" ", str(record.get("title") or ""))), _first_family(record),
             bool(_types(record) & (_BOOK_TYPES | _REVIEW_TYPES)), id(record)) for record in records]
    flagged = 0
    for record in records:
        signals = review_signals(record, pool)
        likely = is_likely(signals)
        record["likely_book_review"] = likely
        if likely:
            record["review_signals"] = signals
            flagged += 1
        else:
            record.pop("review_signals", None)
    return flagged
