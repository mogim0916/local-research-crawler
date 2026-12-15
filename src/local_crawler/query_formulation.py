"""Conservative formulation for the general web provider boundary."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .query_intent import QueryPlan


# The index tokenization limits on quote count and length do not apply here.
_QUOTES = re.compile(
    r'(?<![\\\x60])(?P<ticks>\x60+)(?!\x60)[\s\S]*?(?P=ticks)(?!\x60)'
    r'|(?<!\\)"(?:\\[\s\S]|[^"\\])*"'
    r"|(?<![\w\\])'(?:\\[\s\S]|[^'\\]|(?<=\w)'(?=\w))*'(?!\w)"
    r"|(?<!\w)‘(?:[^’]|(?<=\w)’(?=\w))*’(?!\w)"
    r"|“[^”]*”|《[^》]*》|〈[^〉]*〉|「[^」]*」|『[^』]*』"
    r"""|(?P<uncertain>[\x60"“”‘《》〈〉「」『』«»„]|(?<!\w)['’])"""
)
_ENGLISH_REQUEST = re.compile(
    r"\A\s*(?:(?:[Cc]an|[Cc]ould|[Ww]ould)\s+you\s+(?:please\s+)?|[Pp]lease\s+)"
    r"(?:find|look\s+up|show\s+me|tell\s+me)\s+"
)
_KOREAN_REQUEST = re.compile(r"\s+(?:찾아|알려|보여)\s*(?:줘|주세요|줄래요?|주실래요?)[.?!。？！]*\s*\Z")
_DANGLING_NEGATION = re.compile(r"(?:\A|\s)(?:안|못)\Z")
_SENTENCE_FORM = re.compile(
    r"[!?。？！]|\.(?=\s|$)|"
    r"\A\s*(?:what|why|when|where|who|how|is|are|can|could|does|do|would|please|find|show|tell)\s|"
    r"(?:\A|\s)(?:알려줘|찾아줘|보여줘|비교해줘|설명해줘|주세요|싶어요|무엇|어떻게|왜)(?=\s|\Z)",
    re.IGNORECASE,
)
_SPACE = re.compile(r"\s+")


def _fold_unquoted(text: str, quotes: list[re.Match[str]], *, keywords_only: bool = False) -> str:
    if any(quote.lastgroup == "uncertain" for quote in quotes):
        return text
    outside = []
    start = 0
    for quote in quotes:
        outside.append(text[start:quote.start()])
        start = quote.end()
    outside.append(text[start:])
    if keywords_only and _SENTENCE_FORM.search(" ".join(outside)):
        return text
    parts = []
    for plain, quote in zip(outside, quotes):
        parts.extend((_SPACE.sub(" ", plain), quote[0]))
    parts.append(_SPACE.sub(" ", outside[-1]))
    return "".join(parts).strip()


def _contains_hint(text: str, hint: str) -> bool:
    text = _fold_unquoted(text, list(_QUOTES.finditer(text)))
    hint = _fold_unquoted(hint, list(_QUOTES.finditer(hint)))
    # Keep dotted versions, paths and hyphenated names distinct.
    return bool(re.search(rf"(?<!\w)(?<!\w[.:/-]){re.escape(hint)}(?!\w|[.:/-]\w)", text))


def formulate_provider_queries(
    plan: QueryPlan, raw_query: str, context: str | None = None, language: str | None = None
) -> list[str]:
    """Return one provider query from validated inputs.

    Supply the original context so its full wording is available. The caller
    applies the provider length limit to the result before dispatch. Language
    remains provider metadata and does not affect literal formulation.
    """
    hints = (context.strip(), *plan.must_include) if context else plan.must_include
    quotes = list(_QUOTES.finditer(raw_query))
    query = raw_query
    if not any(quote.lastgroup == "uncertain" for quote in quotes):
        topic = _KOREAN_REQUEST.sub("", _ENGLISH_REQUEST.sub("", raw_query)).strip()
        if topic == raw_query.strip():
            query = _fold_unquoted(raw_query, quotes, keywords_only=True)
        elif re.search(r"\w", topic) and not _DANGLING_NEGATION.search(topic):
            if not any(_contains_hint(raw_query, hint) and not _contains_hint(topic, hint) for hint in hints):
                query = topic

    for hint in hints:
        # A longer supplied phrase can carry this entire hint without repetition.
        if any(len(other) > len(hint) and _contains_hint(other, hint) for other in hints):
            continue
        if not _contains_hint(query, hint):
            query = f"{query} {hint}"
    return [query]
