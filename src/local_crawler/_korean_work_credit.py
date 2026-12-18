"""Explicit creator and title conflicts in Korean quotation requests."""

import re
from typing import NamedTuple
import unicodedata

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
    r"귀속|미상|미확인|오류|오인|오해|오기|오표기|잘못|정정|수정|추정|논란|이견|진위|위작|불일치|"
    r"본명|필명|가명|예명|개명|개제|원제|공동|공저|맞는지|여부|누구|아닐|오자|오탈자|착오|혼동|반박|부정|"
    r"(?:작가|저자)(?:인지|명|가 맞)|저작권|동명|사칭|틀린|틀렸|함께 그(?:린|렸)|(?:인용|발췌)하지"
)


class _Credit(NamedTuple):
    name: str
    role: str | None
    kind: str | None = None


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


def work_conflict(query: str, body: str) -> str | None:
    """Require one shared identifier and a directly conflicting second one."""
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (not (target := _TITLE.search(query)) or not target[2].strip()
            or _CAUTION.search(query) or _DISPUTED.search(query)
            or not (wanted := _request(query, target))):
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
