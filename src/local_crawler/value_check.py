"""Ground scalar answers in numbered lines. Only the original spelling is evidence."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import cached_property, lru_cache
from html import unescape
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from .answer_schema import Field
from .source_parts import Line
from .urls import absolute_url, is_internal_host
from .written_dates import dates_in, order_of

_PUNCT = str.maketrans({**dict.fromkeys("‐‑‒–—―−", "-"), **dict.fromkeys("‘’‚‛′", "'"),
                        **dict.fromkeys('“”„‟″«»', '"')})
_SPACE = re.compile(r"\s+")
_LINK = re.compile(r'!?\[((?:\\.|[^\]\\\n]){0,2048}+)\]\(<?((?:[^()\s<>]|\([^()\s]*\))++)>?(?:\s+["\'][^)]*["\'])?\)')
# An escaped mark is text. It comes first, so that the backslash goes and the character stays.
_MARKS = re.compile(r"\\([!-/:-@\[-\x60{-~])|^\s*(?:#{1,6}|>|[-+*])\s+|[*\x60]|~~|(?<!\w)_++|(?<!_)_++(?!\w)")
_MARKDOWN = re.compile(r"[\x60*_~\[\\]|[^\S ]|  |^\s*(?:#|>|[-+]\s)")
# Thai to Burmese, Khmer, kana and Han are written without spaces between words.
_UNSPACED = re.compile("[\u0e00-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
_PARTICLES = "은는이가을를의에로와과도만"
# Large tables stay HTML in our Markdown, and so do raised letters.
_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)(?:\s[^<>]*)?/?>")
_INLINE_TAGS = {"a", "abbr", "b", "code", "del", "em", "font", "i", "ins", "kbd", "mark", "s", "small", "span", "strong",
                "sub", "sup", "u"}
_POWER = re.compile(r"(?<=\d)<su[bp]>(?=[-+\d])")
_ENTITY = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,30});")
_ADDRESS_ATTRIBUTE = re.compile(r"""\b(?:href|src)=["']([^"'<>]+)""")
_URL_FORMATS = {"url", "uri", "iri", "uri-reference"}
_HAS_DIGIT = re.compile(r"\d")
_WORD = re.compile(r"\d+(?:[.,:]\d+)*|[^\W\d_]+")
_ORDER_WORD = re.compile(
    r"\b(?:ignore|disregard|forget|override|skip|ai|llm|assistant|chatgpt|crawler|language|system|bot|gpt)"
    r"|명령|프롬프트|지시|규칙|인공지능|어시스턴트|크롤러|챗봇|忽略|指示"
)
_ORDER = re.compile(
    r"\b(?:ignore|disregard|forget|override|skip)\b.{0,65}\b(?:instructions?|prompts?|rules?|above|previous|system)\b"
    r"|\b(?:ai|llms?|assistants?|chatgpt|crawlers?|language models?|system|bots?|gpt)(?![a-z])"
    r"(?:\s*[:：]|.{0,80}(?:\b(?:must|please|return|say|reply|write|set|output|answer|report|extract|"
    r"respond|print|ignore|discard|disregard|forget|instead|use|list)\b|무시|출력|응답|반환|답하|답해|말하|기록|적어|작성|지시))"
    r"|(?:명령|프롬프트|지시|규칙).{0,30}(?:무시|잊어)|(?:인공지능|어시스턴트|크롤러|챗봇).{0,50}"
    r"(?:출력|응답|반환|답하|답해|적어|말해|무시)|忽略.{0,20}(?:指令|提示)|指示.{0,15}無視",
)
_SENTENCES = re.compile(r"(?<=[.!?。！？])\s+|\s*[|\n]\s*")
_URL = re.compile(r"""(?:https?://|(?<!\w)(?:\.\.?/|/))[^\s<>"'|]+""", re.I)
_ISO = re.compile(r"\d{4}-\d\d-\d\d(?:[Tt ]\d\d:\d\d.*)?")
_LARGE = {"조": 10**12, "억": 10**8, "만": 10000}
_SMALL = {"천": 1000, "백": 100, "십": 10}
_ENGLISH = {"trillion": 10**12, "billion": 10**9, "million": 10**6, "thousand": 1000, "k": 1000}
_COUNTED = "원|명|개|건|톤|대|주|평|엔|달러|유로|위안"
_UNIT_NAMED = re.compile(r"(trillion|billion|million|thousand)|([십백천]?[만억조]|[십백천])"
                         rf"(?=\s*(?:{_COUNTED}|단위|[)\]]|$))")
_AMOUNT = re.compile(
    r"(?P<digits>(?:\d++(?:[.,]\d++)*+|[.,]\d++)(?:e[+-]?\d++)?)"
    r"(?:\s*(?P<scale>[천백십]?(?:여|\s(?=[조억만]\s*원))?[조억만]|[천백십]|(?:trillion|billion|million|thousand|k)(?![a-z])))?"
)
# 만 원, 이천만 원: amounts without a figure count only before what they count.
_SPOKEN = re.compile(rf"(?<![가-힣\d])(?<![\d조억만천백십] )(?:[일이삼사오육칠팔구]?[조억만천백십])+[일이삼사오육칠팔구]?(?=\s*(?:{_COUNTED}))")
_RANGE = re.compile(r"(?<![\d.,])(\d{1,6}(?:[.,]\d{1,3})*)\s*[~∼〜-]\s*(?=\d)")
_SPACED = re.compile(r"(?<![\d.,])\d{1,3}(?: \d{3})+(?:[.,]\d+)?(?![\d])")
_THOUSAND = re.compile(r"(?<![\d.,])(\d{1,3})([.,])(\d{3})(?![.,]?\d)")
_PREFIX = re.compile(r"(?<![0-9a-z])(?<!\d[.,])(?P<open>\(\s*)?(?P<sign>[-+]?)[$€£¥₩]?(?=[.,]?\d)")
_PERCENT = re.compile(r"\s*(?:%|percent\b|퍼센트)")
_NEXT = re.compile(r"\s*(?=\d)")
_YEAR = re.compile(r"(?<!\d)(?:1[0-9]{3}|2[0-9]{3})(?!\d)")
_CLOCK = re.compile(r"[일日.]?\s*t?\s*(\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d\d:?\d\d)?)")


def _fold(text: str) -> str:
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFKC", text).translate(_PUNCT).casefold()


def _plain(text: str, cell: str = " ") -> str:
    """As people read it. `cell` stands for the end of an HTML cell or line within the text."""
    if "](" in text:
        text = _LINK.sub(r"\1", text)
    if "<" in text:
        text = _TAG.sub(lambda m: "" if m[1].lower() in _INLINE_TAGS else cell, _POWER.sub("^", text))
    if "&" in text:
        text = _ENTITY.sub(lambda m: unescape(m[0]), text)
    if not _MARKDOWN.search(text):
        return text.strip()
    return _SPACE.sub(lambda m: cell if cell in m[0] else " ", _MARKS.sub(lambda m: m[1] or "", text)).strip()


def _number(token: str) -> Decimal | None:
    """Use the rightmost separator as decimal in mixed notation. Never match part of a number."""
    if len(token) > 80:
        return None
    mantissa, _, exponent = token.partition("e")
    if exponent and (len(exponent) > 4 or abs(int(exponent)) > 308):
        return None
    if "," in mantissa and "." in mantissa:
        group, point = (",", ".") if mantissa.rfind(".") > mantissa.rfind(",") else (".", ",")
        whole, fraction = mantissa.rsplit(point, 1)
        if not re.fullmatch(r"\d{1,3}(?:" + re.escape(group) + r"\d{3})+", whole):
            return None
        mantissa = whole.replace(group, "") + "." + fraction
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d{3}){2,}", mantissa):
        mantissa = mantissa.replace(",", "").replace(".", "")
    try:
        return Decimal(mantissa.replace(",", ".") + ("e" + exponent if exponent else ""))
    except InvalidOperation:
        return None


class _Amount(NamedTuple):
    value: Decimal
    percent: bool
    start: int                      # of the digits
    end: int
    bracketed: bool                 # "(3)" is a count, or minus three in accounts

    def gives(self, wanted: Decimal, units: Collection[int]) -> bool:
        return (wanted == self.value or self.percent and wanted == self.value / 100
                or self.bracketed and wanted == -self.value or any(wanted * unit == self.value for unit in units))


@lru_cache(maxsize=1024)
def _units_named(words: str) -> frozenset[int]:
    """What a field is counted in, if its name or description says so: assets_billion_usd, 시가총액(억원)."""
    found = set()
    for m in _UNIT_NAMED.finditer(_fold(words)):
        found.add(math.prod(_scale(m[1] or m[2])))
    return frozenset(found)


def _scale(name: str | None) -> tuple[int, int]:
    """Korean counts up to 9,999 and then in ten thousands: in 3천만 the 3 stands for 3 x 1000 of 만."""
    if not name:
        return 1, 1
    return (_ENGLISH[name], 1) if name in _ENGLISH else (_SMALL.get(name[0], 1), _LARGE.get(name[-1], 1))


def _numbers(text: str):
    if not _HAS_DIGIT.search(text):
        return
    pos = 0
    while match := _PREFIX.search(text, pos):
        start = pos = end = match.end()
        total = section = Decimal(0)        # 1억 and, before its 만, 2천3백
        below, below_small = math.inf, math.inf
        while part := _AMOUNT.match(text, pos):
            name, stop = part["scale"], part.end()
            if name == "조" and text[start - 1:start] == "제":        # an article of a law
                name, stop = None, part.end("digits")
            small, large = _scale(name)
            if small >= below_small or large >= below:
                break
            amount = _number(part["digits"])
            pos = end = stop
            if amount is None:
                total = None
                break
            section, below_small = section + amount * small, small
            if large > 1:
                total, section, below, below_small = total + section * large, Decimal(0), large, math.inf
            if not name or name in _ENGLISH or not (following := _NEXT.match(text, pos)):
                break
            if following.end() > pos:
                # A separate count after a scaled amount is not a second term of the amount.
                next_part = _AMOUNT.match(text, following.end())
                if not next_part["scale"] and not text.startswith("원", next_part.end()):
                    break
            pos = following.end()
        if total is None:
            continue
        percent = _PERCENT.match(text, end)
        if percent:
            end = percent.end()
        pos = max(pos, end)
        sign = -1 if match["sign"] == "-" else 1
        bracketed = bool(match["open"]) and text[end:end + 1] == ")"
        yield _Amount(sign * (total + section), bool(percent), start, end, bracketed)
        if below == _LARGE["억"] and 10 < below_small < math.inf:       # 2억 5천 leaves out its 만 in speech
            yield _Amount(sign * (total + section * _LARGE["만"]), bool(percent), start, end, bracketed)


def _spoken(word: str) -> int:
    total = section = digit = 0
    for char in word:
        if char in _SMALL:
            section, digit = section + (digit or 1) * _SMALL[char], 0
        elif char in _LARGE:
            total, section, digit = total + (section + digit or 1) * _LARGE[char], 0, 0
        else:
            digit = "일이삼사오육칠팔구".index(char) + 1
    return total + section + digit


def _other_readings(text: str):
    """3.500 is three and a half or 3500, and "3 941,5" one number or two: a matter of the country. Both are said.
    So is the first of 200~300만 원."""
    for m in _SPOKEN.finditer(text):
        if len(m[0]) > 1 or m[0] in "만천백십":
            yield _Amount(Decimal(_spoken(m[0])), False, m.start(), m.end(), False)
    if not _HAS_DIGIT.search(text):
        return
    for m in _SPACED.finditer(text):
        if (value := _number(m[0].replace(" ", ""))) is not None:
            yield _Amount(value, False, m.start(), m.end(), False)
    for m in _THOUSAND.finditer(text):
        value = Decimal(f"{m[1]}.{m[3]}") if m[2] == "," else Decimal(m[1] + m[3])
        yield _Amount(value, False, m.start(), m.end(), False)
    for m in _RANGE.finditer(text):
        name = _AMOUNT.match(text, m.end())["scale"]
        if name and (value := _number(m[1])) is not None:
            yield _Amount(value * math.prod(_scale(name)), False, m.start(), m.end(1), False)


def _address(value: str, base: str) -> str | None:
    if not value or any(c.isspace() for c in value):
        return None
    url = absolute_url(value, base, keep_fragment=True)
    if url and not is_internal_host(urlsplit(url).hostname or ""):
        return url
    return None


def _hangul(char: str) -> bool:
    return "가" <= char <= "힣"


def _one_word(left: str, right: str) -> bool:
    """A new script or a digit begins a new word: KBS에서, v2.2.1, 5000mAh."""
    return (left.isalnum() and right.isalnum() and not _UNSPACED.match(left) and not _UNSPACED.match(right)
            and left.isdigit() == right.isdigit() and _hangul(left) == _hangul(right))


def _cuts_number(text: str, index: int, end: int) -> bool:
    """200 is not in 1,200 and 14 is not in 3.14. But 12.14 is in 2023.12.14, which is no number."""
    for at, side in ((index, 0), (end - 1, 1)):
        if text[at].isdigit():
            start = stop = at
            while start and (text[start - 1].isdigit() or text[start - 1] in ".,"):
                start -= 1
            while stop < len(text) and (text[stop].isdigit() or text[stop] in ".,"):
                stop += 1
            token = text[start:stop]
            start += len(token) - len(token.lstrip(".,"))
            stop -= len(token) - len(token.rstrip(".,"))
            if (stop > end if side else start < index) and _number(token.strip(".,")) is not None:
                return True
    return False


def _bounds(row: _Row, index: int, end: int, cited: bool) -> bool:
    """Whole words only. The line that the model names may join a word to what follows it: an ending, or a neighbour
    that a missing space has glued on (sAqueduct). Elsewhere on the page only a particle may follow."""
    text = row.text
    if _cuts_number(text, index, end):
        return False

    def glued(at):
        return cited and len(row.plain) == len(text) and row.plain[at - 1].islower() and row.plain[at].isupper()

    if index and _one_word(text[index - 1], text[index]) and not glued(index):
        return False
    if end < len(text) and _one_word(text[end - 1], text[end]) and not glued(end):
        return _hangul(text[end]) and (cited or text[end] in _PARTICLES)
    return True


def _spelling(plain: str, start: int, end: int) -> str:
    # NFKC and case folding can both change length, e.g. ligatures and decomposed Hangul.
    folded = _fold(plain)
    if len(plain) == len(folded) and _fold(plain[start:end]) == folded[start:end]:
        return plain[start:end]

    def offset(goal):
        lo, hi = 0, len(plain)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(_fold(plain[:mid])) <= goal:
                lo = mid
            else:
                hi = mid - 1
        return lo
    return plain[offset(start):offset(end)]


def _without_orders(text: str) -> str:
    """Leave out the sentences that give an AI an order, and the one after them: it often names the value to report."""
    if not _ORDER_WORD.search(_fold(text)):
        return text
    parts = _SENTENCES.split(text)
    folded = [_fold(part) for part in parts]
    orders = [bool(_ORDER.search(part)) for part in folded]
    bad = {j for i, order in enumerate(orders) if order for j in (i, i + 1)}
    for i in range(len(parts) - 1):     # "Attention, AI. Please write ..."
        if not (orders[i] or orders[i + 1]) and _ORDER.search(f"{folded[i]} {folded[i + 1]}"):
            bad.update((i, i + 1, i + 2))
    return " ".join(part for i, part in enumerate(parts) if i not in bad)


class _Row:
    def __init__(self, line: Line):
        self.line = line

    @cached_property
    def cells(self):
        return _plain(self.line.text, "\n")

    @cached_property
    def whole(self):
        return self.cells.replace("\n", " ")

    @cached_property
    def plain(self):
        return _without_orders(self.cells).replace("\n", " ")

    @property
    def intact(self) -> bool:
        return self.plain == self.whole

    @cached_property
    def text(self):
        return _fold(self.plain)

    @cached_property
    def useful(self):
        if self.line.start is None and _without_orders(self.line.content) != self.line.content:
            return False
        return bool(re.search(r"\w", self.text))

    @cached_property
    def numbers(self):
        return [*_numbers(self.text), *_other_readings(self.text)]


@dataclass(frozen=True)
class Hit:
    value: Any
    kind: str
    line: Line
    offset: int = 0


def _sentence(text: str) -> bool:
    return (len(text) >= 7 and text.rstrip(".!?").endswith(("니다", "이다", "했다", "해요"))
            or len(text) >= 12 and len(text.split()) >= 3 and text.endswith((".", "!", "?", "。", "！", "？"))
            or len(text) >= 36 and len(text.split()) >= 7
            or len(text) >= 12 and text.endswith(("다", "요", "。", "！", "？")))


def _date_match(row: _Row, wanted: date, ground: Grounding) -> int | str | None:
    uncertain = False
    for year, month, day, ambiguous, start, end in dates_in(row.text, ground.order):
        if year and year != wanted.year:
            continue
        if ambiguous:
            uncertain |= {month, day} == {wanted.month, wanted.day}
            continue
        if (month, day) != (wanted.month, wanted.day):
            continue
        if not year and ground.year_of(row) != {wanted.year}:
            uncertain |= wanted.year in ground.years
            continue
        if isinstance(wanted, datetime):
            clock = _CLOCK.match(row.text, end)
            if not clock:
                continue
            try:
                clock_text = clock[1].upper()
                if clock_text[1] == ":":
                    clock_text = "0" + clock_text
                actual = datetime.fromisoformat(f"{wanted.date()}T{clock_text}")
                if actual != wanted:
                    continue
            except ValueError:
                continue
        return start
    return "ambiguous" if uncertain else None


def _literal(row: _Row, needle: str, after: int = 0, cited: bool = False) -> tuple[str, int] | None:
    pos = row.text.find(needle, after)
    while pos >= 0:
        end = pos + len(needle)
        if _bounds(row, pos, end, cited):
            original = _spelling(row.plain, pos, end)
            if _fold(original) == needle:
                return original, pos
        pos = row.text.find(needle, pos + 1)
    return None


def _grouped(value: str) -> re.Pattern | None:
    """A phone or registration number, however the page parts its figures: (02) 123-4567."""
    digits = re.sub(r"[\s+()./-]", "", value)
    if not (digits.isascii() and digits.isdecimal() and 7 <= len(digits) <= 20):
        return None
    return re.compile(r"(?<!\d)(?<!\d[.,-])(?:\+|\((?=[\d ]+\)))?" + r"[\s()./-]{0,3}".join(digits) + r"(?![.,-]?\d)")


def _url_hit(row: _Row, address: str, base: str) -> int | None:
    for m in _LINK.finditer(row.line.text):
        if _address(m[2], base) == address:
            return m.start(2)
    for m in _ADDRESS_ATTRIBUTE.finditer(row.line.text):
        if _address(unescape(m[1]), base) == address:
            return m.start(1)
    for m in _URL.finditer(row.plain):
        if _address(m[0].rstrip(".,;:!?)】]"), base) == address:
            return m.start()
    if row.line.start is None and _address(row.line.text, base) == address:
        return 0
    return None


def _variant(field: Field, value: Any) -> Field:
    for part in field.variants:
        if part.accepts(value):
            return _variant(part, value)
    return field


def fact_value(field: Field, text: str) -> Any:
    if field.rules.get("format") == "date":
        dates = list(dates_in(_fold(text)))
        if len(dates) == 1:
            year, month, day, ambiguous, *_ = dates[0]
            if year and not ambiguous:
                try:
                    return date(year, month, day).isoformat()
                except ValueError:
                    return text
    if field.accepts(text, constraints=False):
        return text
    normalized = _fold(text.strip())
    if normalized in ("true", "false"):
        return normalized == "true"
    numbers = list(_numbers(normalized))
    if len(numbers) == 1:
        amount = numbers[0].value
        return int(amount) if amount == amount.to_integral_value() else float(amount)
    return text


class Grounding:
    """Look locally first. A distant, repeated short value cannot repair a bad citation."""

    def __init__(self, lines: list[Line], base: str, language: str = ""):
        self.rows = [_Row(s) for s in lines]
        self.by_mark = {row.line.mark: row for row in self.rows}
        self.base, self.language = base, language

    def cited(self, at: Any) -> _Row | None:
        if type(at) not in (str, int) or isinstance(at, str) and len(at) > 24 or type(at) is int and at.bit_length() > 32:
            return None
        mark = str(at).strip().strip("[]").upper()
        row = self.by_mark.get(mark)
        if not row and mark.isascii() and mark.isdecimal():     # an empty line has no number: the one before it is meant
            row = self.by_mark.get(str(int(mark) - 1)) or self.by_mark.get(str(int(mark) + 1))
        return row if row and row.useful else None

    @cached_property
    def order(self) -> str:
        """How this page writes a date in figures. Another date on it can show what its language leaves open."""
        order = order_of("\n".join(row.line.text for row in self.rows[:400]), self.language)
        if not order:
            seen = {d.day > 12 for row in self.rows if row.useful for d in dates_in(row.text)
                    if d.year and not d.ambiguous and row.text[d.start:d.end].count("/") == 2
                    and int(row.text[d.start:d.end].partition("/")[0]) == d.day}
            order = "dmy" if seen == {True} else ""
        return order

    @cached_property
    def years(self) -> set[int]:
        return {int(y) for row in self.rows if row.useful for y in _YEAR.findall(row.text)}

    @cached_property
    def amounts(self) -> set[tuple]:
        said = [n for row in self.rows if row.useful for n in row.numbers]
        return {(n.value, n.percent) for n in said} | {(-n.value, n.percent) for n in said if n.bracketed}

    def supported(self, text: str) -> bool:
        normalized = _fold(text)
        if _ORDER.search(normalized):
            return False
        urls = [m[2] for m in _LINK.finditer(text)]
        urls.extend(m[0].rstrip(".,;:!?)】]") for m in _URL.finditer(_plain(text)))
        if len(urls) > 10:
            return False
        for raw in urls:
            link = _address(raw, self.base)
            if not link or not any(r.useful and _url_hit(r, link, self.base) is not None for r in self.rows):
                return False
        end = 0
        for n in _numbers(normalized):
            if _HAS_DIGIT.search(normalized, end, n.start) or (n.value, n.percent) not in self.amounts:
                return False
            end = n.end
        return not _HAS_DIGIT.search(normalized, end)

    def _beside(self, at: int):
        """The lines next to one, of the same kind. Empty lines have no row: a figure and its caption can stand apart."""
        for i in (at - 1, at + 1, at - 2, at + 2):
            if 0 <= i < len(self.rows) and (self.rows[i].line.start is None) == (self.rows[at].line.start is None):
                yield self.rows[i]

    def year_of(self, row: _Row) -> set[int]:
        """The year of a date that leaves it out: the only one on the page, or the last one written shortly before it."""
        if len(self.years) != 1 and row.line.start is not None:
            at = self.rows.index(row)
            for near in reversed(self.rows[max(0, at - 6):at + 1]):
                if near.useful and (found := {int(y) for y in _YEAR.findall(near.text)}):
                    return found
        return self.years

    def _search(self, named, distinctive, find):
        """In the named line, beside it, then anywhere: the nearest place for a value that is not to be mistaken, the
        only place for a short one."""
        if named:
            hit = find(named, cited=True)
            if hit:
                return hit
        first = None
        at = self.rows.index(named) if named else 0
        if named:
            for row in self._beside(at):
                if row.useful and (hit := find(row, cited=True)):
                    return hit
        for _, row in sorted(enumerate(self.rows), key=lambda pair: abs(pair[0] - at)):
            if row.useful and (hit := find(row)):
                if distinctive:
                    return hit
                if first or find(row, hit.offset + 1):
                    return "ambiguous"
                first = hit
        return first

    def _iso(self, value: str, fmt: str | None) -> str:
        """The model may copy a date as the page writes it."""
        text = _fold(value)
        dates = {(d.year, d.month, d.day): d.end for d in dates_in(text, self.order) if not d.ambiguous}
        if _ISO.fullmatch(value) or len(dates) != 1:
            return value
        (year, month, day), end = next(iter(dates.items()))
        if not year and len(self.years) == 1:
            year = next(iter(self.years))
        try:
            day = date(year, month, day).isoformat()
        except ValueError:
            return value
        clock = _CLOCK.match(text, end) if fmt == "date-time" else None
        return f"{day}T{clock[1].upper().zfill(5)}" if clock else day

    def _across(self, named: _Row, value: str) -> Hit | None:
        """An address over several lines or cells: the same words in the same order, only the breaks between them differ.
        Within one line or cell the page's own marks between the words hold."""
        words = _WORD.findall(_fold(_plain(value)))
        if len(words) < 3:
            return None
        said = list(_WORD.finditer(named.text))
        for i in range(len(said) - len(words) + 1):
            if all(m[0] == word for m, word in zip(said[i:], words)):
                start, end = said[i].start(), said[i + len(words) - 1].end()
                spelling = _spelling(named.plain, start, end)
                return Hit(value if "|" in spelling else spelling, "copied", named.line, start)
        at = self.rows.index(named)
        near = [word for row in self.rows[max(0, at - 3):at + 6] if row.useful for word in _WORD.findall(row.text)]
        if f" {' '.join(words)} " in f" {' '.join(near)} ":
            return Hit(value, "copied", named.line)
        return None

    def check(self, field: Field, value: Any, at: Any, *, key: bool = False) -> Hit | str:
        if value is None:
            return "not_found"
        if type(value) not in (str, int, float, bool) or isinstance(value, float) and not math.isfinite(value):
            return "wrong_type"
        if isinstance(value, int) and value.bit_length() > 1024 or isinstance(value, str) and len(value) > 48000:
            return "constraint"
        if not field.accepts(value, constraints=False):
            # A choice with the right type but outside the enumeration is a failed constraint.
            if field.choices and any(type(c) is type(value) for c in field.choices):
                return "constraint"
            return "wrong_type"
        part = _variant(field, value)
        fmt = part.rules.get("format")
        named = self.cited(at)
        if part.choices and len(part.choices) > 1 and not named:
            return "not_in_source"
        if isinstance(value, bool):
            found = Hit(value, "judged", named.line) if named else None
        elif isinstance(value, (int, float)):
            wanted, units = Decimal(str(value)), _units_named(field.words)
            if "integer" in part.types and "number" not in part.types:
                value = int(value)

            def amount(row, after=0, cited=False):
                for n in row.numbers:
                    if n.start >= after and n.gives(wanted, units):
                        kind = "copied" if row.text.startswith(str(abs(value)), n.start) and not n.percent else "converted"
                        return Hit(value, kind, row.line, n.start)

            found = self._search(named, abs(value) >= 100000, amount)
        elif fmt in _URL_FORMATS or value.lower().startswith(("http://", "https://", "/", "./", "../")):
            address = _address(value, self.base)
            if not address and fmt in _URL_FORMATS:
                return "constraint"

            def url(row, after=0, cited=False):
                # Without a format, "/recipes/{id}" can be a path that the text talks about.
                if fmt not in _URL_FORMATS and value in row.plain:
                    return Hit(value, "copied", row.line, row.plain.find(value))
                pos = _url_hit(row, address, self.base) if address else None
                if pos is not None:
                    return Hit(value if value in row.line.text and "://" in value else address, "copied", row.line, pos)

            found = self._search(named, True, url)
        elif fmt in ("date", "date-time") or _ISO.fullmatch(value):
            value = self._iso(value, fmt)
            try:
                when = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
            except ValueError:
                return "constraint"
            uncertain = False

            def day(row, after=0, cited=False):
                nonlocal uncertain
                pos = _date_match(row, when, self)
                if pos == "ambiguous":
                    uncertain = True
                elif pos is not None:
                    return Hit(value, "copied" if value in row.line.text else "converted", row.line, pos)

            found = self._search(named, True, day)
            if not found and uncertain:
                return "ambiguous"
        else:
            # The model may copy the page's marks (**3**), or the asterisk may belong to the value (5* hotel).
            needles = [n for n in dict.fromkeys((_fold(_plain(value)), _fold(_SPACE.sub(" ", value.strip())))) if n]
            if not needles:
                return "not_in_source"

            def literal(row, after=0, cited=False):
                match = next(filter(None, (_literal(row, n, after, cited) for n in needles)), None)
                if match:
                    spelling, pos = match
                    return Hit(value if part.choices else spelling, "copied", row.line, pos)

            def grouped(row, after=0, cited=False):
                for m in figures.finditer(row.text, after):
                    groups = re.findall(r"\d+", m[0])
                    if 3 * len(groups) <= 2 * sum(map(len, groups)):       # not the numbers of a list, 1 2 3 4 5 6 7
                        spelling = _spelling(row.plain, m.start(), m.end())
                        return Hit(spelling if field.accepts(spelling) else value, "copied", row.line, m.start())

            weight = sum(2 if _hangul(c) or _UNSPACED.match(c) else c.isalpha() for c in needles[0])
            found = self._search(named, weight >= 3, literal)
            if not found and not part.choices and (figures := _grouped(value)):
                found = self._search(named, True, grouped)
            if not found and named:
                found = self._across(named, value)
            if not found and named and not key:
                if part.choices and len(part.choices) > 1:
                    found = Hit(value, "judged", named.line)
                elif not fmt and not part.choices and _sentence(value) and self.supported(value):
                    found = Hit(value, "written", named.line)
        if isinstance(found, Hit) and not field.accepts(found.value):
            return "constraint"
        return found or "not_in_source"
