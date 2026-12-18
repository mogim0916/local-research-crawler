"""Explicit creator and title evidence in Korean quotation requests."""

import re
from typing import NamedTuple
import unicodedata

from ._korean_claim import COORDINATE, COPULA, NEGATED, QUOTE, STATEMENTS, asserted_quote, prose
from ._korean_institution import _CAUTION, _UNKNOWN_ARTIST, _WORK_DELIMITERS, _WORK_MARK

_TITLE = re.compile(r"([〈《「『])([^〈〉《》「」『』\n]{1,120})([〉》」』])(?=[은는이가을를의에\s.]|$)")
_PREFIX = re.compile(
    r"(?<!\S)([가-힣]{3,4})(?: (작가|화가|시인|소설가|저자))?"
    r"(?:의(?: (작품|그림|회화|유화|수채화|판화|시집|소설|소설집|수필집|저서|책))?|[이가] (그린|쓴)) $"
)
_REQUEST = re.compile(r"에서(?:는)? ([가-힣]{3,4})[이가] (?:(?:그림을 |삽화를 )?(그린)|(?:글을 )?쓴) ")
_CLAUSE = re.compile(
    r"([가-힣]{3,4})[은는이가] "
    r"(?:(?:[가-힣]+ )?(글|서문)을 (?:쓰|썼)|((?:[가-힣]+ ){0,12})[가-힣]+[을를] (?:그리|그렸))"
)
_ENDING = re.compile(r"(?:습니다|다)[.。]?$")
_OMITTED = re.compile(r"[은는을를] (?:(?:[가-힣]+ ){0,3}[가-힣]+에서 )?제외(?:했|됐|되었|하였)" + _ENDING.pattern)
_REFERENCE = re.compile(r"작가|저자|화가|작품|제목|그림|표기|설명|기록|출처|(?:해당|[그이위앞]) (?:내용|문장)")
_DISPUTED = re.compile(
    r"귀속|미상|미확인|오류|오인|오해|오기|오표기|잘못|정정|수정|추정|추측|논란|논쟁|이견|진위|위작|불일치|"
    r"본명|필명|가명|예명|개명|개제|원제|공동|공저|맞는지|여부|누구|아닐|오자|오탈자|착오|혼동|반박|부정|"
    r"(?:작가|저자)(?:인지|명|가 맞)|저작권|동명|사칭|틀린|틀렸|함께 그(?:린|렸)|(?:인용|발췌)하지"
)


class _Credit(NamedTuple):
    name: str
    role: str | None
    kind: str | None = None
    role_term: str | None = None


class WorkEvidence(NamedTuple):
    conflict: str | None = None
    role_term: str | None = None


def _prefix(text, *, query=False):
    match = _PREFIX.search(text) if query else _PREFIX.match(text)
    if not match or text[:match.start()].endswith(("와 ", "과 ", "및 ", "또는 ", "그리고 ")):
        return None
    name, role, kind, verb = match.groups()
    if not (role or kind or verb) or _UNKNOWN_ARTIST.search(name):
        return None
    if verb == "그린" or role == "화가" or kind in {"유화", "수채화", "회화", "판화", "그림"}:
        role = "그림"
    elif verb == "쓴":
        role = "글"
    return _Credit(name, role, kind)


def _request(query, title):
    before, after = query[:title.start()], query[title.end():]
    if (not re.search("인용|그대로|발췌", before + after) or _WORK_MARK.search(before + after)
            or _WORK_DELIMITERS[title[1]] != title[3]):
        return None
    credit = _prefix(before, query=True)
    if match := _REQUEST.match(after):
        if credit or _UNKNOWN_ARTIST.search(match[1]):
            return None
        return _Credit(match[1], "그림" if match[2] else "글")
    return credit


def _action(clause):
    if (match := _CLAUSE.fullmatch(clause)) and not _UNKNOWN_ARTIST.search(match[1]):
        # An intervening subject can own the predicate instead of the topic.
        if match[3] and match[3].endswith(("이 ", "가 ")):
            return None
        return _Credit(match[1], match[2] or "그림")


def _roles(after, wanted):
    # Each role needs its own subject and affirmative predicate under this
    # title. Do not interpret words inside the depicted scene as predicates.
    if not (start := re.match(r"에서(?:는)? ", after)) or not (end := _ENDING.search(after)):
        return None
    clauses = re.split(r"(?:고|으며),? (?=[가-힣]{3,4}[은는이가] )", after[start.end():end.start()])
    if len(clauses) != 2:
        return None
    first, second = map(_action, clauses)
    if not first or not second or {first.role, second.role} != {"그림", "글"}:
        return None
    if wanted.name in {first.name, second.name}:
        return next((c for c in (first, second) if c.role == wanted.role), None)


def _reported(before, after, wanted, initial):
    if not before:
        return _roles(after, wanted)
    credit = _prefix(before)
    if not credit or _CAUTION.search(after):
        return None
    # Keep generic possessives tied to the paragraph lead.
    if not initial and credit.role not in {"그림", "글"}:
        return None
    if credit.name != wanted.name and wanted.name in (before + after).replace(" ", ""):
        return None
    # A poem named inside a collection is not a second book credit.
    marks = _WORK_MARK.findall(after)
    if marks and not (credit.kind == "시집" and after.startswith("에") and marks == ["「", "」"]):
        return None
    return credit


_CREDIT_TITLE = re.compile(rf"({_WORK_MARK.pattern})(.{{1,120}}?)({_WORK_MARK.pattern})")
_LABEL = re.compile(r"(?:[의은는] )?((?:작가|글쓴이|지은이|저자|그린이|화가|글|그림|옮긴이|소장자)[은는이가도]) ([가-힣]{2,10})")
_KINDS = frozenset("회화 유화 수채화 판화 목판화 사진 조각 시집 소설 소설집 수필집 동화집 그림책".split())
_FOLLOWUP = re.compile(r"(?:(?:맞[으다]면|있[으다]면|그렇게|그렇다면|그럼) |(?:해당|그) (?:문장|구절|대목|문구))")
_OCCUPATION = r"(?:화가|작가|시인|저자|소설가|삽화가)"
_CREATOR = rf"(?:{_OCCUPATION} )?([가-힣]{{2,6}})(?: {_OCCUPATION})?[이가은는]"
_DESCRIBED = re.compile(_CREATOR + r" (그린|쓴)(?: [가-힣]{1,12}[이가은는])?")
_PREDICATE = re.compile(r" (그렸|썼)(?:다|습니다)?$")
_ASSIGNED = re.compile(r" 맡았(?:다|습니다)$")


def _assignments(sentence, *, request=False):
    """Bind a named credit to its title before comparing either of them."""
    title = None
    shared = _PREDICATE.search(sentence)
    assigned = _ASSIGNED.search(sentence)
    assignments = []
    for part in COORDINATE.split(_ASSIGNED.sub("", sentence)):
        if work := _CREDIT_TITLE.search(part):
            if _WORK_DELIMITERS.get(work[1]) != work[3] or not work[2].strip():
                return []
            title = work[2].replace(" ", "")
            before, after = part[:work.start()].strip(), part[work.end():].strip()
            qualifier = before.rpartition(" ")[-1]
            kind = qualifier if qualifier in _KINDS else None
        elif title:  # Another explicitly labelled role for the same work.
            before, after = "", part
        else:
            return []
        if _WORK_MARK.search(before + after):
            return []
        role_term = None
        if label := _LABEL.fullmatch(after):
            role_term, name = label.groups()
            role = role_term[:-1]
            if request and role == "소장자":  # Ownership is not a creator request.
                return []
            if assigned:
                if not name.endswith(("이", "가")):
                    return []
                name = name[:-1]
            elif not request:
                if sentence.endswith(part) and not COPULA.search(name):
                    return []
                name = COPULA.sub("", name)
            if role in {"글쓴이", "지은이", "저자"}:
                role = "글"
            elif role in {"그린이", "화가"}:
                role = "그림"
        elif (creator := _DESCRIBED.fullmatch(before)) and (not after or COPULA.fullmatch(after)):
            name, role = creator[1], "그림" if creator[2] == "그린" else "글"
        elif action := _PREDICATE.search(part) or shared:
            # A subject may precede or follow its object. Only the verb may
            # be omitted from an earlier clause and supplied at the end.
            tail = _PREDICATE.sub("", after)
            if not before and re.match("[은는을를] ", tail):
                subject = tail[2:]
            elif tail in {"을", "를"}:
                subject = before
            else:
                return []
            if not (creator := re.fullmatch(_CREATOR, subject)):
                return []
            name, role = creator[1], "그림" if action[1] == "그렸" else "글"
        else:
            return []
        if not 2 <= len(name) <= 6 or _UNKNOWN_ARTIST.search(name):
            return []
        assignments.append((title, _Credit(name, role, kind, role_term)))
    return assignments


def _declared_evidence(claim, body):
    requested = _assignments(claim, request=True)
    if len(requested) != 1 or len(body) > 64_000:
        return WorkEvidence()
    title, wanted = requested[0]
    text = unicodedata.normalize("NFC", body)
    if _DISPUTED.search(text):
        return WorkEvidence()
    changed_title = False
    observed = None
    for sentence in prose(text):
        compact = sentence.replace(" ", "")
        if title not in compact and wanted.name not in compact:
            if _REFERENCE.search(sentence) and NEGATED.search(sentence):
                return WorkEvidence()
            continue
        if (len(sentence) > 400 or _CAUTION.search(sentence) or re.search("예시|만약", sentence)
                or not (assignments := _assignments(sentence))):
            return WorkEvidence()
        for other, credit in assignments:
            if credit.role != wanted.role:
                continue
            if wanted.kind and credit.kind != wanted.kind:
                if title == other and not credit.kind:
                    return WorkEvidence()  # The unqualified title might be this work.
                continue
            if title == other:
                if observed and observed.name != credit.name:
                    return WorkEvidence()
                observed = credit
            elif credit.name == wanted.name:
                changed_title = True
    if not observed:
        return WorkEvidence("record_title_mismatch" if changed_title else None)
    if observed.name == wanted.name:
        return WorkEvidence(role_term=wanted.role_term if observed.role_term else None)
    # In -이라고, 이 can also be the last syllable of the name.
    if observed.name == wanted.name + "이" or wanted.name == observed.name + "이":
        return WorkEvidence()
    return WorkEvidence("record_artist_mismatch")


def work_conflict(query: str, body: str) -> str | None:
    """Require one shared identifier and a directly conflicting second one."""
    return work_evidence(query, body).conflict


def work_evidence(query: str, body: str) -> WorkEvidence:
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if not _WORK_MARK.search(query) or _CAUTION.search(query) or _DISPUTED.search(query):
        return WorkEvidence()
    # Only attach a follow-up quotation instruction referring back to the
    # reported fact. Keep ordinary questions and unrelated sentences separate.
    parts = STATEMENTS.split(query)
    if (len(parts) == 2 and parts[0].endswith(("?", "？"))
            and _FOLLOWUP.match(parts[1]) and QUOTE.search(parts[1])):
        query = parts[0][:-1] + " " + parts[1]
    if claim := asserted_quote(query):
        return _declared_evidence(claim, body)
    return WorkEvidence(_prose_conflict(query, body))


def _prose_conflict(query, body):
    if not (target := _TITLE.search(query)) or not target[2].strip() or not (wanted := _request(query, target)):
        return None

    title = target[2].replace(" ", "")
    text = unicodedata.normalize("NFC", body)
    found = omitted = None
    possible_creator = False
    for line_no, line in enumerate(text.splitlines()):
        line = " ".join(line.split())
        if not line:
            continue
        if line.startswith("#"):
            if _DISPUTED.search(line) or _WORK_MARK.search(line) and wanted.name in line.replace(" ", ""):
                return None
            continue
        for index, part in enumerate(re.split(r"(?<=[.!?。！？]) +", line)):
            if _DISPUTED.search(part):
                return None
            if not (work := _TITLE.search(part)):
                if _WORK_MARK.search(part) or _REFERENCE.search(part) and _CAUTION.search(part):
                    return None
                if wanted.name in part.replace(" ", ""):
                    # A signed foreword does not establish a painting credit.
                    note = _action(_ENDING.sub("", part))
                    if (not note or note.name != wanted.name or wanted.role not in {"그림", "글"}
                            or note.role == wanted.role):
                        possible_creator = True
                continue

            before, after = part[:work.start()], part[work.end():]
            current = work[2].replace(" ", "")
            if (not current or _WORK_DELIMITERS[work[1]] != work[3] or _CAUTION.search(before)
                    or "?" in part or "？" in part):
                return None
            # A work explicitly omitted from this entry is not a second
            # description. Any other pair of statements is ambiguous.
            if not before and current == title and _OMITTED.fullmatch(after) and after.count("제외") == 1:
                omitted = line_no
                continue
            if found or not (found := _reported(before, after, wanted, initial=index == 0)):
                return None
            other, source = current, line_no

    if not found or found.role != wanted.role:
        return None
    if found.kind and wanted.kind and found.kind != wanted.kind:
        return None
    if (title == other and wanted.role and found.name != wanted.name
            and not possible_creator and omitted is None):
        return "record_artist_mismatch"
    if (wanted.name == found.name and found.kind == wanted.kind and title != other
            and (omitted == source or title not in "".join(text.split()) and other not in title)):
        return "record_title_mismatch"
    return None
