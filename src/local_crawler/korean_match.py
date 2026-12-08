"""Bounded lexical spacing matches; no source edits, aliases or translation."""

from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata

AUXILIARY_WEIGHT = .65
MAX_TERMS = 64
MAX_TERM_LENGTH = 32
_WORD = re.compile(r"[가-힣A-Za-z0-9]+(?:\.\d+)*")
_SPACE = r"[ \t]{0,4}"


@dataclass(frozen=True)
class AuxiliaryTerm:
    literal: str
    parts: tuple[str, ...]
    kind: str
    pattern: str


@dataclass(frozen=True)
class AuxiliaryMatch:
    term: AuxiliaryTerm
    start: int
    end: int


def _pattern(compact):
    pieces = re.findall(r"[가-힣]|[a-z]+|\d+(?:\.\d+)*", compact)
    if "".join(pieces) != compact:
        return None
    pattern = _SPACE.join(re.escape(piece) for piece in pieces)
    if re.search(r"[a-z]", compact):
        pattern = r"(?<![a-z0-9_.-])" + pattern + r"(?![a-z0-9_]|[.,]\d)"
    elif compact[-1].isdigit():
        pattern += r"(?!\d|[.,]\d)"
    return pattern


@lru_cache(maxsize=128)
def auxiliary_terms(query: str) -> tuple[AuxiliaryTerm, ...]:
    """At most 64 adjacent lexical forms, each 2..32 compact characters.

    Hangul spacing and letter/digit boundaries are eligible. Digits, signs,
    identifier punctuation and ASCII word/word spacing are never removed.
    """
    query = unicodedata.normalize("NFC", query).casefold()
    words = list(_WORD.finditer(query))[:MAX_TERMS]
    result, seen = [], set()
    for index, first in enumerate(words):
        if first.start() and query[first.start() - 1] in "-_.:/":
            continue
        for width in range(1, min(4, len(words) - index) + 1):
            group = words[index:index + width]
            if any(not re.fullmatch(r"[ \t]{1,4}", query[a.end():b.start()]) for a, b in zip(group, group[1:])):
                break
            last = group[-1]
            if last.end() < len(query) and query[last.end()] in "-_.:/":
                continue
            parts = tuple(word.group() for word in group)
            compact = "".join(parts)
            if not 2 <= len(compact) <= MAX_TERM_LENGTH:
                continue
            hangul = bool(re.search(r"[가-힣]", compact))
            mixed = bool(re.search(r"[가-힣a-z]", compact) and re.search(r"\d", compact))
            if not hangul and not mixed:
                continue
            # Separate ASCII words are not a spacing equivalence.
            if any(re.search(r"[a-z]$", a) and re.match(r"[a-z]", b) for a, b in zip(parts, parts[1:])):
                continue
            literal = query[first.start():last.end()]
            if literal in seen:
                continue
            pattern = _pattern(compact)
            if pattern is None:
                continue
            seen.add(literal)
            result.append(AuxiliaryTerm(literal, parts,
                "letter_digit_boundary" if mixed else "korean_spacefold", pattern))
            if len(result) >= MAX_TERMS:
                return tuple(result)
    return tuple(result)


def _source_ranges(text, ranges):
    """Map requested NFC/casefold positions in one pass over source clusters."""
    points = sorted({point for left, right in ranges for point in (left, right - 1)})
    mapped, pointer, consumed, start, state = {}, 0, 0, 0, 0
    for index in range(len(text) + 1):
        char = text[index] if index < len(text) else ""
        point = ord(char) if char else 0
        combines = ((state == 1 and 0x1161 <= point <= 0x1175)
                    or (state == 2 and 0x11A8 <= point <= 0x11C2))
        if index > start and char and (unicodedata.combining(char) or combines):
            state = state + 1 if combines else 0
            continue
        if index > start:
            length = len(unicodedata.normalize("NFC", text[start:index]).casefold())
            while pointer < len(points) and points[pointer] < consumed + length:
                mapped[points[pointer]] = (start, index)
                pointer += 1
            consumed += length
            if pointer == len(points):
                break
        start = index
        state = (1 if 0x1100 <= point <= 0x1112 else
                 2 if 0xAC00 <= point <= 0xD7A3 and (point - 0xAC00) % 28 == 0 else 0)
    return [(mapped[left][0], mapped[right - 1][1]) for left, right in ranges]


def auxiliary_matches(text: str, terms: tuple[AuxiliaryTerm, ...]) -> tuple[AuxiliaryMatch, ...]:
    """Return first changed-spacing occurrence per form, at source offsets."""
    if not terms or not text:
        return ()
    normalized = unicodedata.normalize("NFC", text).casefold()
    found = []
    for term in terms[:MAX_TERMS]:
        for match in re.finditer(term.pattern, normalized):
            if match.group() != term.literal:
                found.append((term, match.start(), match.end()))
                break
    if not found:
        return ()
    spans = _source_ranges(text, [(left, right) for _, left, right in found])
    return tuple(AuxiliaryMatch(term, left, right) for (term, _, _), (left, right) in zip(found, spans))
