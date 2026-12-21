"""Compare a single quoted Korean work fact in ordinary prose.

Only a complete, co-scoped statement can supply a conflicting value. A
different edition, an unrelated predicate or an unresolved correction calls
for withholding the quotation, without inferring the opposite proposition.
"""

import re
from typing import NamedTuple
import unicodedata

from ._korean_claim import STATEMENTS, _OPEN, _REPORT, prose
from ._korean_institution import _CAUTION, _WORK_DELIMITERS, _WORK_MARK


class WorkEvidence(NamedTuple):
    conflict: str | None = None
    role_term: str | None = None
    # True requires a local re-check after passage selection. None leaves
    # ordinary matching alone. False never asserts a contradiction.
    bound: bool | None = None


class _Fact(NamedTuple):
    field: str
    value: str
    scope: str = ""
    issuer: str = ""
    year: str = ""


_REQUEST = re.compile(r"원문|근거|인용|발췌|그대로|뒷받침|따 *[줘주]|옮겨 *[줘주]")
_NON_ASSERTION = re.compile(
    r"확인|반[례론박]|검증|틀렸|바로잡|비판|인지|검색|예시|만약|가령|또는|[과와] | 및 |맞[나아]|사실인|근거가 있"
)
_POSSIBLE = re.compile(r"추정|소문|예정|미상|미정|예시|만약|오류|논란|공동|가정|[?？]")
_SUBJECT = re.compile(r"^(?:에서(?:는)?|[은는이가을를의]) +")
_END = re.compile(r"(?:입니다|이다|습니다|다)$")
_DATE_DETAIL = re.compile(r" *\d{1,2}월(?: *\d{1,2}일)?| (?:봄|여름|가을|겨울)")
_YEAR = re.compile(r"(?<!\S)([12]\d{3}) *년(?:도)?(?:" + _DATE_DETAIL.pattern + r")?(?:에는?|[은이])?(?= |$)")
_EARLIER_ACTION = re.compile(r"(?<!\S)\d{4}년에? (?:번역|집필|탈고|완성|교정)(?:하고|했으며),? (?=\d{4}년)")
_PUBLISHER = re.compile(r"([가-힣A-Za-z0-9]{1,24}(?:출판사?|문고|서점|서림|사))(?:에서는?|[은는이가의])?")
_EDITION = re.compile(r"(?:[가-힣]{1,8}(?:어판|문판)|한글판|우리말판|원서|원판|국내판|번역판|개정판|초판|초역판|전자책|종이책)")
_EDITION_TOPIC = re.compile(r"^(" + _EDITION.pattern + r")(?:[을를은는이가의])? *")
_RELEASE = re.compile(r"(?:펴?냈|나왔|(?:출간|출판|발간|발행)(?:했|됐|되었|하였))")
_FIRST = re.compile(r"(?:처음(?:으로)?|최초로|초판[을이은]?) *" + _RELEASE.pattern)
_ISSUE_LABEL = re.compile(r"(?:첫|최초) *(?:출간|출판|발행|발간) *(?:연도|년도|시기|일)?[은는이가]?")
_FIRST_YEAR = re.compile(r"처음 (?:펴낸|낸|(?:출간|출판|발행|발간)[한된]) (?:해|연도)[은는이가]?")
_VENUE = r"([가-힣0-9A-Za-z]{1,30}(?:극장|홀|회관|공연장|예술관|센터|무대|강당|당))"
_PREMIERE = re.compile(_VENUE + r"에서 *(?:초연(?:했|됐|되었|하였)|첫 공연을 올렸|처음 공연(?:했|됐))")
_PERFORMANCE = re.compile(r"(?:초연|첫 공연)[은는이가] " + _VENUE + r"에서 (?:열렸|이뤄졌)")
_PLACE = re.compile(r"(?:초연[된한] (?:곳|장소)|초연 *장소|초연지|첫 공연 *장소)[은는이가] *" + _VENUE)
_STAGE = re.compile(r"(?:연극|뮤지컬|오페라|무용극|공연|인형극|마당극|가극|발레)$")
_INSTITUTION = re.compile(r"(?<!\S)([가-힣0-9A-Za-z]{1,24}(?:극단|오페라단|발레단|미술관|박물관))(?:에서|[이가은는의])?(?= |$)")
_ARTIST = re.compile(r"(?<!\S)([가-힣]{2,6})(?: (?:작가|화가|판화가))?(?:의|[이가] 그린)$")
_MEDIA = frozenset("목판화 석판화 동판화 실크스크린 리놀륨판화 유화 수채화 수묵화 과슈화".split())
_MEDIUM_LABEL = re.compile(r"^(?:제작 )?(?:기법|종류|매체)[은는이가] *")
_MEDIUM_ACTION = re.compile(r"([가-힣]{2,10})(?: 기법으)?로 (?:제작했|제작됐|제작되었|만들었|찍었|그렸)")
_LENGTH = re.compile(r"(장편|중편|단편)(?:소설)?")
_MAKING = re.compile(r"(?:찍어 *낸|찍은|그려 *낸|그린|제작한|새긴|만든)$")
_PART = re.compile(r"표지|삽화|포스터|원작|초판|후속작|수록작|부록|복제본")
_OTHER_SUBJECT = re.compile(r"[는이가의] |[·,，]|[과와] | 및 |아니|혼합|복합|함께")
_FIELD = {
    "premiere": re.compile(r"초연|공연|장소|재연|상연|개막"),
    "medium": re.compile(r"기법|매체|판화|그림|" + "|".join(sorted(_MEDIA))),
    "first_publication": re.compile(r"출간|발행|발간|출판|판본|초판|펴냈|냈다|나왔"),
    "fiction_length": _LENGTH,
}
_RETRACTION = re.compile(r"정정|철회|취소|바로잡|번복|무효|오기로|사실(?:이 아니|과 다)|잘못(?:된|됐|되었)")
REVISION_LEAD = re.compile(r"^(?:\[?정정\]?[:：]?|바로잡습니다[:：]?|정정하면[,，]?) +")
DENIED_VALUE = re.compile(r"[이가] (?:아니다|아닙니다)$")
_UNCERTAIN = re.compile(r"아닌|않|[?？]|예정|요청|여부|아니라")
_REFERENCE = re.compile(r"^(?:이|위|해당|그|앞선|기존|이전|종전) *(?:내용|기록|발표|설명|문구|표기|안내|주장|정보|공지|사실)")
_COORDINATED = re.compile(r"(?<=[됐했었왔냈이])(?:고|으며),? +(?=[^.!?]{0,60}[〈《「『‘“])")


def retracts(sentence: str, same_field: bool) -> bool:
    """An explicit cancellation of this field or the preceding statement."""
    if not _RETRACTION.search(sentence) or _UNCERTAIN.search(sentence):
        return False
    return bool(same_field or _REFERENCE.match(sentence)
                or re.match(r"^(?:다시 )?(?:정정|철회|취소|바로잡)", sentence))


def contrast(sentence: str) -> tuple[str, str] | None:
    """Return candidate sides of one nominal correction for local parsing.

    Check both sides again under the same subject and predicate. These
    fragments are never emitted and do not establish a fact by themselves.
    """
    left, marker, new = sentence.partition(" 아니라 ")
    if not marker or not new or "아니" in new:
        return None
    prefix, space, old = left.rpartition(" ")
    if space and old.endswith(("이", "가")):
        return left[:-1], prefix + " " + new
    return None


def edition_name(label: str) -> str:
    """Normalize only an explicit language alias, never a country of publication."""
    return "한국어판" if label == "우리말판" else label


def _publication(before: str, after: str) -> _Fact | None:
    after = _EARLIER_ACTION.sub("", after)
    years = _YEAR.findall(before + " " + after)
    if len(years) != 1:
        return None
    prefix = _YEAR.sub("", before).strip()
    issuer = _PUBLISHER.fullmatch(prefix) if prefix else None
    if prefix and not issuer:
        return None
    rest = " ".join(_YEAR.sub("", after).split())
    edition = _EDITION_TOPIC.match(rest)
    if edition:
        rest = rest[edition.end():]
    if not (_FIRST.fullmatch(rest) or _ISSUE_LABEL.fullmatch(rest) or _FIRST_YEAR.fullmatch(rest)
            or edition and edition[1] == "초판" and _RELEASE.fullmatch(rest)):
        return None
    return _Fact("first_publication", years[0], edition_name(edition[1]) if edition else "", issuer[1] if issuer else "")


def _fact(before: str, after: str) -> _Fact | None:
    tail = _SUBJECT.sub("", after)
    institution = _INSTITUTION.search(before)
    issuer = institution[1] if institution else ""
    venue_clause = _YEAR.sub("", tail).strip()
    if place := _PLACE.fullmatch(tail) or _PREMIERE.fullmatch(venue_clause) or _PERFORMANCE.fullmatch(venue_clause):
        years = _YEAR.findall(before + " " + tail)
        if len(years) > 1:
            return None
        stage = _STAGE.search(before)
        return _Fact("premiere", place[1], stage[0] if stage else "", issuer, years[0] if years else "")
    if "년" in before or "년" in tail:
        return _publication(before, tail)
    if length := _LENGTH.fullmatch(tail):
        return _Fact("fiction_length", length[1])
    # Permit a process description only immediately before the medium.
    # e.g. "검은 잉크로 찍어 낸 석판화". A composition with two media
    # or another subject is not an exclusive classification.
    if after.startswith("의") and not _MEDIUM_LABEL.match(tail):
        return None
    if not issuer and (artist := _ARTIST.search(before)):
        issuer = artist[1]
    if (process := _MEDIUM_ACTION.fullmatch(tail)) and process[1] in _MEDIA:
        return _Fact("medium", process[1], issuer=issuer)
    description, _, value = _MEDIUM_LABEL.sub("", tail).rpartition(" ")
    if value in _MEDIA and (not description or _MAKING.search(description)
                            and not _OTHER_SUBJECT.search(description) and not _PART.search(description)
                            and not any(medium in description for medium in _MEDIA)):
        return _Fact("medium", value, issuer=issuer)
    return None


def _marked(sentence: str) -> tuple[str, str, str] | None:
    if len(sentence) > 400 or len(marks := list(_WORK_MARK.finditer(sentence))) != 2:
        return None
    left, right = marks
    title = sentence[left.end():right.start()].replace(" ", "")
    if not title or _WORK_DELIMITERS.get(left[0]) != right[0]:
        return None
    return sentence[:left.start()].strip(), title, sentence[right.end():].strip()


def _requested(query: str) -> tuple[str, _Fact] | None:
    if not (work := _marked(query)):
        return None
    intent = work[0] + " " + work[2]
    if (not _REQUEST.search(intent) or _OPEN.search(intent) or _NON_ASSERTION.search(intent)
            or _DATE_DETAIL.search(intent)):
        return None
    parts = STATEMENTS.split(query)
    if len(parts) > 2 or len(parts) == 2 and re.search(r"[?？]|\d|인용|원문|근거", parts[0]):
        return None
    if (not (report := _REPORT.fullmatch(parts[-1]))
            or not _REQUEST.search(report[2]) or not (marked := _marked(report[1]))):
        return None
    before, title, after = marked
    if fact := _fact(before, after.removesuffix("다")):
        return title, fact
    return None


def _statements(text: str):
    for sentence in prose(text):
        # Only split if both works have their own explicit predicate and
        # marked title. A shared predicate cannot be copied backwards.
        if len(sentence) <= 400 and len(_WORK_MARK.findall(sentence)) == 4:
            parts = _COORDINATED.split(sentence)
            if len(parts) == 2 and all(_marked(part) for part in parts):
                yield parts[0] + "다"
                yield parts[1]
                continue
        yield sentence


def _possible_match(wanted: _Fact, before: str, after: str) -> bool:
    """Do not withhold solely because an adjunct or paraphrase was not parsed."""
    if wanted.field == "first_publication":
        return (_YEAR.findall(before + " " + after) == [wanted.value]
                and (not wanted.scope or any(edition_name(e) == wanted.scope for e in _EDITION.findall(after)))
                and (not wanted.issuer or wanted.issuer in before)
                and bool(_FIRST.search(after) or _ISSUE_LABEL.search(after)))
    if wanted.value not in after:
        return False
    if wanted.field == "premiere":
        return bool(re.search(r"초연|첫 공연|처음 공연", after) and not re.search(r"재연|재공연", after))
    return not _PART.search(after)


def attribute_evidence(query: str, body: str, headings: tuple[str, ...]) -> WorkEvidence:
    """Read self-contained assignments. Never join a year or place across titles."""
    if len(body) > 64_000 or not (request := _requested(query)):
        return WorkEvidence()
    title, wanted = request
    field = _FIELD[wanted.field]
    values = set()
    scoped = False
    revised = False
    competing = unresolved = False
    text = unicodedata.normalize("NFC", body)
    # Only a single, matching institutional heading can disambiguate a
    # catalogue or programme with no local issuer. A book's publisher
    # must be part of the publication statement itself.
    header = (line for line in text.splitlines() if line.lstrip().startswith("# "))
    institutions = {name for line in (*header, *headings) for name in _INSTITUTION.findall(line)}
    for sentence in _statements(text):
        marked = _marked(sentence)
        if not marked:
            if _WORK_MARK.search(sentence):
                if title in sentence.replace(" ", ""):
                    return WorkEvidence()  # Multi-work or malformed statement.
            elif scoped and retracts(sentence, bool(field.search(sentence)
                                                    and not re.search("강좌|수업|행사|신청", sentence))):
                values.clear()
                revised = True
                unresolved = False
            continue
        before, other, after = marked
        scoped = False
        if other != title:
            competing |= bool(field.search(after))
            continue
        correction = bool(REVISION_LEAD.match(before + " "))
        if correction:
            before = REVISION_LEAD.sub("", before + " ").strip()
        elif retracts(before + " " + after, bool(field.search(after))):
            values.clear()
            revised = True
            unresolved = False
            continue
        if not _END.search(after):
            continue
        denied = bool(DENIED_VALUE.search(after))
        after = DENIED_VALUE.sub("", after) if denied else _END.sub("", after)
        if pair := contrast(after):
            old, new = (_fact(before, side) for side in pair)
            if old and new and old.field == new.field and old.scope == new.scope:
                after = pair[1]
                correction = True
        if _POSSIBLE.search(before + " " + after) or _CAUTION.search(after):
            if field.search(after):
                competing = True
            continue
        observed = _fact(before, after)
        if not observed:
            unresolved |= _possible_match(wanted, before, after)
            competing |= bool(field.search(after) or wanted.field == "first_publication"
                              and _YEAR.search(before + " " + after))
            continue
        issuer = observed.issuer
        if (not issuer and wanted.issuer and wanted.field != "first_publication"
                and institutions == {wanted.issuer}):
            issuer = wanted.issuer
        if (wanted.field != observed.field or wanted.scope and wanted.scope != observed.scope
                or wanted.field == "first_publication" and not wanted.scope and observed.scope not in {"", "초판"}
                or wanted.year and wanted.year != observed.year
                or wanted.issuer and wanted.issuer != issuer):
            competing = True
            continue
        scoped = True
        if denied:
            if observed.value == wanted.value:
                revised = True
                values.clear()
            competing = True
            continue
        if correction:
            revised = True
            unresolved = False
            values.clear()
        values.add(observed._replace(issuer=issuer))
    if unresolved:
        return WorkEvidence(bound=False if revised or any(v.value != wanted.value for v in values) else None)
    if not values:
        return WorkEvidence(bound=False if competing or revised else None)
    if len(values) != 1:
        return WorkEvidence(bound=False)
    observed = values.pop()
    if observed.value == wanted.value:
        return WorkEvidence(bound=True)
    if (revised or observed.scope != wanted.scope or wanted.value in observed.value
            or observed.value in wanted.value):
        return WorkEvidence(bound=False)
    return WorkEvidence("quotation_attribute_mismatch")
