"""Read only explicit propositions in Korean quotation requests."""

import re
from typing import NamedTuple
import unicodedata

from ._korean_institution import _CAUTION, _WORK_DELIMITERS, _WORK_MARK, conflicting_publisher

QUOTE = re.compile(r"인용|발췌|그대로|원문(?:으로|에서|을 (?:보여|옮겨|읽어))")
STATEMENTS = re.compile(r"[\r\n]|(?<=[.!?。！？])\s+")
SOURCE_LEAD = re.compile(r"^(?:[가-힣]{1,20} ){0,3}자료에서 ")
NEGATED = re.compile(r"아니|아닌|아님|아닙|않|없|불가|미제공|(?<!\w)(?:안|못)(?!\w)")
_OPEN = re.compile(
    r"누구|무엇|어디|언제|어느|어떤|몇 *시|관련|비교|대조|차이|맞는지|사실인지|여부|"
    r"정정|수정|잘못|틀린|또는|각각|모두|말고|인용하지|발췌하지|"
    r"(?:기사|문서|자료|사이트|페이지|링크)[을를]? *(?:찾|검색)"
)
_REPORT = re.compile(r"(.+?)(?:이?라|(?:이었|였)다|(?<=다))[고는] ([가-힣 ]{1,70})[.?!。！？]?$")
# Retain the local predicate stem in a coordinated pair such as "시작하고 ...".
COORDINATE = re.compile(r"(?:(?<=[이하되렸썼])(?:고|으?며),?|고(?= [가-힣]{1,12}[은는] )|[,，]) +")
COPULA = re.compile(r"(?:입니다|이?다|(?:이었|였)(?:다|습니다)|이)$")


def asserted_quote(query):
    """A supplied answer before -라고/-다는, not an open question about a label."""
    if (len(query) > 240 or _OPEN.search(query)
            or not (match := _REPORT.fullmatch(query)) or not QUOTE.search(match[2])):
        return None
    return SOURCE_LEAD.sub("", match[1])


def prose(body):
    for part in STATEMENTS.split(body):
        part = " ".join(part.split())
        if part and not part.startswith("#"):
            yield part.rstrip(".。!")


class _Marked(NamedTuple):
    before: str
    title: str
    after: str


def _marked(sentence):
    if len(sentence) > 400 or len(marks := list(_WORK_MARK.finditer(sentence))) != 2:
        return None
    left, right = marks
    if _WORK_DELIMITERS.get(left[0]) != right[0]:
        return None
    title = sentence[left.end():right.start()].replace(" ", "")
    if not re.fullmatch("[가-힣0-9]{2,80}", title):
        return None
    return _Marked(sentence[:left.start()].strip(), title, sentence[right.end():].strip())


def _single_difference(fields, claim, body):
    """A missing field, a partial name or an alternative elsewhere is inconclusive."""
    conflict = None
    for reason, wanted, observed in fields:
        if isinstance(wanted, set):  # Compatible clock readings include ambiguous AM/PM.
            if not wanted.isdisjoint(observed):
                continue
        elif wanted == observed:
            continue
        elif not wanted or not observed or wanted in body or observed in claim:
            return None
        if conflict:
            return None
        conflict = reason
    return conflict


def marked_quote_conflict(query, body, *readers):
    """Compare one marked subject and its explicit arguments in one sentence.

    Readers must account for the same predicate and the same scope on both
    sides. No field is evidence for a stronger match, even if they all agree.
    """
    if len(query) > 240 or len(body) > 64_000 or not _WORK_MARK.search(query):
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (STATEMENTS.search(query) or COORDINATE.search(query) or not (claim := asserted_quote(query))
            or re.search(r"확인|검증|비판|반[례론]|부[정인]|어떻게|왜|검색|찾|인지| 맞|[과와] | 및 |하면", query)
            or not (target := _marked(claim))):
        return None
    body = unicodedata.normalize("NFC", body)
    # A source lead stripped by asserted_quote may contain a publisher.
    if lead := SOURCE_LEAD.match(query):
        publisher = lead[0].removesuffix("자료에서 ").strip()
        if publisher not in body or conflicting_publisher(body, publisher):
            return None
    if (sum(1 for _ in _WORK_MARK.finditer(body)) != 2 or re.search(r"[?？{}]|예시|예문|만약", body)
            or any(_CAUTION.search(s) or NEGATED.search(s) or re.search("누군|바로잡|변경|바뀌|취소", s)
                   for s in (query, body))):
        return None
    sentence = next((s for s in prose(body) if _WORK_MARK.search(s)), "")
    if not (source := _marked(sentence)):
        return None
    compact = "".join(body.split())
    # A bare heading may repeat the title without making a second assertion.
    if (compact.count(source.title) > 1
            and sum(s.replace(" ", "").count(source.title) for s in prose(body)) != 1):
        return None
    for reader in readers:
        if fields := reader(target, source, query, body):
            return _single_difference(fields, claim.replace(" ", ""), compact)
    return None
