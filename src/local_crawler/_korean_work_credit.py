"""Explicit creator and title evidence in Korean quotation requests."""

import re
from typing import NamedTuple
import unicodedata

from ._korean_claim import COORDINATE, COPULA, NEGATED, QUOTE, STATEMENTS, _OPEN, _REPORT, asserted_quote, prose
from ._korean_institution import _CAUTION, _UNKNOWN_ARTIST, _WORK_DELIMITERS, _WORK_MARK
from ._korean_work_facts import (
    DENIED_VALUE, REVISION_LEAD, WorkEvidence, _EDITION, _requested, attribute_evidence, contrast, edition_name, retracts,
)
from .query_polarity import denied_spans

_TITLE = re.compile(r"([〈《「『])([^〈〉《》「」『』\n]{1,120})([〉》」』])(?=[은는이가을를의에\s.]|$)")
_PREFIX = re.compile(
    r"(?<!\S)([가-힣]{3,4})(?: (작가|화가|시인|소설가|저자))?"
    r"(?:의(?: (작품|그림|회화|유화|수채화|판화|시집|소설|소설집|수필집|저서|책))?|[이가] (그린|쓴)) $"
)
_REQUEST = re.compile(r"에서(?:는)? ([가-힣]{3,4})[이가] (?:(?:그림을 |삽화를 )?(그린)|(?:글을 )?쓴) ")
_CLAUSE = re.compile(
    r"([가-힣]{2,6})[은는이가] "
    r"(?:([가-힣]+ )?(글|서문)을 (?:쓰|썼)|((?:[가-힣]+ ){0,12})([가-힣]+)[을를] (?:그리|그렸))"
)
_ENDING = re.compile(r"(?:습니다|다)[.。]?$")
_OMITTED = re.compile(r"[은는을를] (?:(?:[가-힣]+ ){0,3}[가-힣]+에서 )?제외(?:했|됐|되었|하였)" + _ENDING.pattern)
_REFERENCE = re.compile(r"작가|저자|화가|작품|제목|그림|표기|설명|기록|출처|주장|사실|(?:해당|[그이위앞]) (?:내용|문장)")
_DISPUTED = re.compile(
    r"귀속|미상|미확인|오류|오인|오해|오표기|잘못|정정|수정|추정|추측|논란|논쟁|이견|진위|위작|불일치|"
    r"오기(?!를? (?:기다|바라|희망|기대))|사실무근|사실과 다|거짓|반증|"
    r"본명|필명|가명|예명|개명|개제|원제|공동|공저|맞는지|여부|누구|아닐|오자|오탈자|착오|혼동|반박|반론|허위|부정|"
    r"(?:작가|저자)(?:인지|명|가 맞)|저작권|동명|사칭|틀린|틀렸|함께 그(?:린|렸)|(?:인용|발췌)하지"
)
_JOINED = ("와 ", "과 ", "및 ", "또는 ", "그리고 ")


class _Credit(NamedTuple):
    name: str
    role: str | None
    kind: str | None = None
    role_term: str | None = None
    edition: str | None = None


def _subject(pattern, before, request):
    # A question may supply source context before the subject. Do not drop a
    # second creator, or infer a name from the end of a longer word.
    match = pattern.search(before) if request else pattern.fullmatch(before)
    if match and not before[:match.start()].endswith(_JOINED):
        return match


def _prefix(text, *, query=False):
    if not (match := _subject(_PREFIX, text, query)):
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


def _action(clause, *, explicit=False):
    if (match := _CLAUSE.fullmatch(clause)) and not _UNKNOWN_ARTIST.search(match[1]):
        # An intervening subject can own the predicate instead of the topic.
        name, modifier, written, scene, drawn = match.groups()
        if (not explicit and not 3 <= len(name) <= 4) or scene and scene.endswith(("이 ", "가 ")):
            return None
        # A foreword or a cover illustration need not be the work's credit.
        if explicit and (modifier or scene or (written or drawn) not in {"글", "그림", "삽화"}):
            return None
        return _Credit(name, written or "그림")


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
_ROLE = r"(?:작가|글쓴이|지은이|저자|그린이|화가|글|그림|삽화|촬영자|옮긴이|번역자|역자|소장자|기증자)"
_CREDIT_REFERENCE = re.compile(_ROLE + r"|필자|귀속")
_OPEN_ROLE = re.compile(rf"(?:의 )?({_ROLE})[은는이가을를] (?:누구|누군|알고 싶)")
_ROLE_LABEL = re.compile(rf"(?<![가-힣])({_ROLE})[은는이가을를의도와과]?(?![가-힣])")
_UNKNOWN_CREDIT = re.compile(rf"({_ROLE})[은는이가] *(?:미상|불명|확인되지 않|알 수 없|밝혀지지 않)")
_CREDIT_EDITION = re.compile(rf"^(?:의 )?({_EDITION.pattern})(?:의)? +")
_UNRELATED_ROLE = re.compile(r"편집|기증|소장|감수|서문|표지|해설")
_LABEL = re.compile(rf"(?:[의은는] )?({_ROLE}[은는이가도을를]) ([가-힣]{{2,10}})")
_ATTRIBUTION = re.compile(rf"({_ROLE}[이가]) ([가-힣]{{2,6}})인(?: ([가-힣]+))?")
_ROLE_NAMES = {"글쓴이": "글", "지은이": "글", "저자": "글", "그린이": "그림", "화가": "그림", "삽화": "그림",
               "감독": "연출", "번역자": "옮긴이", "역자": "옮긴이",
               "촬영자": "촬영", "그린": "그림", "쓴": "글", "촬영한": "촬영", "찍은": "촬영"}
_CLAUSES = re.compile(COORDINATE.pattern + r"|(?:(?<=쓰)|(?<=그리))(?:고|며),? +")
_NOMINAL = re.compile(rf"({_WORK_MARK.pattern}|{_ROLE}[이가은는도] [가-힣]{{2,6}})임을 ")
_MORE_THAN_CREDIT = re.compile(r"[과와] (?!있)|및 |그리고 |인지|검증|비판|예시|진짜|맞나|확인하고")
_DECLARATION = re.compile(
    rf"({_ROLE}[을를] [가-힣]{{2,6}}?)으?로(?= (?:밝힌|적은|명시한|기록한|소개한|표기한|설명한) )"
)
_KINDS = frozenset("회화 유화 수채화 판화 목판화 사진 조각 시집 소설 소설집 수필집 동화집 그림책".split())
_FOLLOWUP = re.compile(r"(?:(?:맞[으다]면|있[으다]면|그렇게|그렇다면|그럼) |(?:해당|그) (?:문장|구절|대목|문구))")
_OCCUPATION = r"(?:화가|작가|시인|저자|소설가|삽화가|사진가)"
_CREATOR = rf"(?:{_OCCUPATION} )?([가-힣]{{2,6}})(?: {_OCCUPATION})?[이가은는]"
_SUBJECT = re.compile(r"(?<!\S)" + _CREATOR + "$")
_DESCRIBED = re.compile(
    r"(?<!\S)" + _CREATOR + r" (그린|쓴|촬영한|찍은)(?: ([가-힣]{1,12}?)(?:의? 제목)?[이가은는])?$"
)
_PREDICATE = re.compile(r" (그렸|썼)(?:다|습니다)?$")
_ASSIGNED = re.compile(r" 맡았(?:다|습니다)$")
_DUTY = re.compile(r"(?:[의은는] )?([가-힣]{2,8})([을를이가은는]) ([가-힣]{2,8})([을를이가은는])")
_AGENT = re.compile(r"[을를] (?:([가-힣]{2,8}로) )?([가-힣]{2,8}한) (?:사람|이)[이가은는] ([가-힣]{2,10})")
_TRANSLATOR = re.compile(r"[을를] (?:([가-힣]{2,8})로 )?(?:옮긴|번역한) (?:사람|이)[이가은는] ([가-힣]{2,10})")


def _role_action(before, after, kind, final):
    if (before and before != kind) or (final and not _ENDING.search(after)):
        return None
    clause = re.sub(r"^(?:에서(?:는)?|[은는]) ", "", after)
    return _action(_ENDING.sub("", clause), explicit=True)


def _marked_credit(part, request):
    before, _, after = part
    if not request and not _ENDING.search(after):
        return None
    if subject := _SUBJECT.fullmatch(before):
        if after[:1] in {"을", "를"} and (verb := _PREDICATE.fullmatch(after[1:])):
            return _Credit(subject[1], "그림" if verb[1] == "그렸" else "글")
        if _ASSIGNED.search(after) and after.startswith(("의 ", "에서 ")):
            before, after = "", before + " " + after.partition(" ")[2]
    if (not request and (creator := _DESCRIBED.fullmatch(before)) and not creator[3]
            and re.match(r"[은는이가] ", after)):
        return _Credit(creator[1], _ROLE_NAMES[creator[2]])
    if before and (not re.fullmatch("[가-힣]{2,6}", before) or before.endswith(("에서", "의"))):
        return None
    if _ASSIGNED.search(after) and (duty := _DUTY.fullmatch(_ASSIGNED.sub("", after))):
        # Either argument may be the topic, but one must identify its case.
        left, a, right, b = duty.groups()
        if a in "을를은는" and b in "이가" or a in "을를" and b in "은는":
            name, role = right, left
        elif b in "을를은는" and a in "이가" or b in "을를" and a in "은는":
            name, role = left, right
        else:
            return None
        return _Credit(name, _ROLE_NAMES.get(role, role), before)
    if agent := _AGENT.fullmatch(after):
        if request and agent[1]:
            return None
        name = agent[3] if request else COPULA.sub("", agent[3])
        return _Credit(name, agent[2], before)
    if credit := _role_action("", after, None, True):
        return credit._replace(kind=before)


def marked_credits(target, source, query, body):
    if (_DISPUTED.search(query) or _DISPUTED.search(body) or _MORE_THAN_CREDIT.search(query)
            or not (wanted := _marked_credit(target, True)) or not (other := _marked_credit(source, False))
            or wanted.kind and wanted.kind != other.kind
            or any(not 2 <= len(c.name) <= 6 or _UNKNOWN_ARTIST.search(c.name) for c in (wanted, other))):
        return None
    # An occupation can identify the same person. Compare different roles
    # only when both clauses explicitly assign them with the same verb.
    if wanted.name != other.name and any(c.name.endswith(("자", "원")) for c in (wanted, other)):
        return None
    if wanted.role != other.role and not (_ASSIGNED.search(target.after) and _ASSIGNED.search(source.after)):
        return None
    return (("record_title_mismatch", target.title, source.title),
            ("record_artist_mismatch", wanted.name, other.name),
            ("quotation_attribute_mismatch", wanted.role, other.role))


_CLAIM_FRAMING = re.compile(
    r"(?:^|(?<=\s)|(?<=[,，]))(?P<claim>(?:[가-힣]{2,8}\s+)?[〈《「『][^〈〉《》「」『』\n]{1,120}[〉》」』]"
    r"[^,，.!?。！？]{2,80}?(?:그렸|썼))다고\s+"
    r"(?:쓸|적을|쓰려고|적으려고|기재할|넣을)\s*(?:건데|하는데|해요|합니다|해)"
    r"(?:\s*[,，]\s*|\s+)(?P<tail>[가-힣0-9 ]{2,70})[.!。！]?$"
)


def _assignments(sentence, *, request=False):
    """Bind a named credit to its title before comparing either of them."""
    title = None
    shared = _PREDICATE.search(sentence)
    assigned = _ASSIGNED.search(sentence)
    assignments = []
    for part in _CLAUSES.split(_ASSIGNED.sub("", sentence)):
        if work := _CREDIT_TITLE.search(part):
            if _WORK_DELIMITERS.get(work[1]) != work[3] or not work[2].strip():
                return []
            title = work[2].replace(" ", "")
            before, after = part[:work.start()].strip(), part[work.end():].strip()
            qualifier = before.rpartition(" ")[-1]
            kind = qualifier if qualifier in _KINDS else None
            edition = None
            if edition_label := _CREDIT_EDITION.match(after):
                edition = edition_name(edition_label[1])
                after = after[edition_label.end():]
        elif title:  # Another explicitly labelled role for the same work.
            before, after = "", part
        else:
            return []
        if _WORK_MARK.search(before + after):
            return []
        role_term = None
        final = sentence.endswith(part)
        if label := _LABEL.fullmatch(after) or (
                _PREDICATE.search(after) and _LABEL.fullmatch(_PREDICATE.sub("", after))):
            if request and work is not None and part[:work.start()].endswith(_JOINED):
                return []
            role_term, name = label.groups()
            role = role_term[:-1]
            local_verb = _PREDICATE.search(after)
            if not request and role_term.endswith(("을", "를")):
                return []
            if local_verb:
                if not request and not local_verb[0].endswith(("다", "습니다")):
                    return []
                if role not in {"그림", "글", "삽화"} or not name.endswith(("이", "가")):
                    return []
                expected_verb = "그렸" if role in {"그림", "삽화"} else "썼"
                if local_verb[1] != expected_verb:
                    return []
                name = name[:-1]
            elif assigned:
                if not name.endswith(("이", "가")):
                    return []
                name = name[:-1]
            elif not request:
                if final and not COPULA.search(name):
                    return []
                if not final and name.endswith("이"):
                    idx_part = sentence.find(part)
                    after_part = sentence[idx_part + len(part):] if idx_part != -1 else ""
                    if shared or not re.match(r"(?:고|으?며)(?:[,，]|\s|$)", after_part):
                        return []
                name = COPULA.sub("", name)
        elif not request and (translated := _TRANSLATOR.fullmatch(after)) and COPULA.search(translated[2]):
            name, role = COPULA.sub("", translated[2]), "옮긴이"
            if translated[1]:
                edition = edition_name(translated[1] + "판")
        elif request and after.startswith("의 "):
            prefix = before.removesuffix(" " + kind) if kind else before
            if not (subject := _subject(_SUBJECT, prefix, request)):
                return []
            name, role = subject[1], after[2:]
            # The final 이 in 글쓴이라는 can be consumed by the report ending.
            if re.fullmatch(_ROLE, role + "이"):
                role += "이"
            if not re.fullmatch(_ROLE, role):
                return []
        elif not request and (label := _ATTRIBUTION.fullmatch(before)):
            role_term, name, noun = label.groups()
            role = role_term[:-1]
            if noun not in {kind, "작품", "책"} or not re.fullmatch(r"(?:[은는이가] .+|입니|이)다", after):
                return []
            if re.search(rf"{_ROLE}[은는이가] ", after):
                return []
        elif (creator := _subject(_DESCRIBED, before, request)) and (not after or COPULA.fullmatch(after)):
            name, role, noun = creator.groups()
            # A place or person photographed can also have a quoted name.
            if role in {"촬영한", "찍은"} and noun not in {"사진", "작품", "제목", None}:
                return []
            kind = noun if noun in _KINDS else None
        elif not request and not assigned and (credit := _role_action(before, after, kind, final)):
            name, role = credit.name, credit.role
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
        if request and role in {"소장자", "기증자"}:
            return []
        assignments.append((title, _Credit(name, _ROLE_NAMES.get(role, role), kind, role_term, edition)))
    return assignments


def _declared_evidence(claim, body):
    requested = _assignments(claim, request=True)
    if len(requested) != 1 or len(body) > 64_000:
        return WorkEvidence()
    title, wanted = requested[0]
    text = unicodedata.normalize("NFC", body)
    disputed = bool(_DISPUTED.search(text))
    other_titles = set()
    mentioned = scoped = False
    observed = None
    revised = ambiguous = False
    for sentence in prose(text):
        compact = sentence.replace(" ", "")
        if _WORK_MARK.search(sentence):
            scoped = False
        elif scoped and retracts(sentence, any(
                _ROLE_NAMES.get(label, label) == wanted.role for label in _CREDIT_REFERENCE.findall(sentence))):
            observed = None
            revised = True
            ambiguous = False
            continue
        if title not in compact and wanted.name not in compact:
            if _REFERENCE.search(sentence) and NEGATED.search(sentence):
                return WorkEvidence()
            continue
        if len(sentence) > 400:
            return WorkEvidence()
        correction = bool(REVISION_LEAD.match(sentence))
        if correction:
            sentence = REVISION_LEAD.sub("", sentence)
        denied = bool(DENIED_VALUE.search(sentence))
        if denied:
            sentence = DENIED_VALUE.sub("이다", sentence)
        if pair := contrast(sentence):
            left, right = _assignments(pair[0] + "이다"), _assignments(pair[1])
            if (len(left) == len(right) == 1 and left[0][0] == right[0][0] == title
                    and left[0][1].role == right[0][1].role == wanted.role):
                correction = True
                sentence = pair[1]
                compact = sentence.replace(" ", "")
        if (_CAUTION.search(sentence) or re.search("예시|만약", sentence)
                or not (assignments := _assignments(sentence))):
            if (title in compact and any(_ROLE_NAMES.get(role, role) == wanted.role
                                        for role in _UNKNOWN_CREDIT.findall(sentence))):
                ambiguous = True
                continue
            if (observed and observed.name != wanted.name and not _WORK_MARK.search(sentence)
                    and _UNRELATED_ROLE.search(sentence)):
                disputed = True
                continue
            return WorkEvidence()
        # An extra mention of the requested name outside any parsed credit
        # can be another attribution, for instance in a relative clause.
        if wanted.name in compact and not any(c.name == wanted.name or wanted.name in t for t, c in assignments):
            return WorkEvidence()
        for other, credit in assignments:
            mentioned |= title == other
            if credit.role != wanted.role or wanted.edition and wanted.edition != credit.edition:
                continue
            if wanted.kind and credit.kind != wanted.kind:
                if title == other and not credit.kind:
                    return WorkEvidence()  # The unqualified title might be this work.
                continue
            if title == other:
                scoped = True
                if denied:
                    if wanted.name == credit.name:
                        observed = None
                        revised = True
                    continue
                if correction:
                    observed = None
                    revised = True
                    ambiguous = False
                if observed and observed.name != credit.name:
                    ambiguous = True
                observed = credit
            elif not denied and credit.name == wanted.name:
                other_titles.add(other)
    if ambiguous:
        return WorkEvidence(bound=False)
    if not observed:
        if not mentioned and len(other_titles) == 1 and not disputed:
            return WorkEvidence("record_title_mismatch")
        return WorkEvidence(bound=False if mentioned or other_titles else None)
    if observed.name == wanted.name:
        return WorkEvidence(role_term=wanted.role_term if observed.role_term and not disputed else None, bound=True)
    # An uncertain source can fail to supply the requested credit without
    # being evidence of the opposite. Do not treat narrative "잘못" in a
    # synopsis as a reason to expose a different illustrator as a match.
    if disputed or revised or observed.edition != wanted.edition:
        return WorkEvidence(bound=False)
    # In -이라고, 이 can also be the last syllable of the name.
    if observed.name == wanted.name + "이" or wanted.name == observed.name + "이":
        return WorkEvidence()
    return WorkEvidence("record_artist_mismatch")


def work_conflict(query: str, body: str) -> str | None:
    """Require one shared identifier and a directly conflicting second one."""
    return work_evidence(query, body).conflict


_ASK_FIELD = re.compile(r"([가-힣0-9 ]{2,32})[은는이가] (?:어디|언제|누구|어느|무엇)")
_NO_RECORD = re.compile(
    r"([가-힣0-9 ]{2,32})[을를] (?:확인|입증)(?:해 줄|할(?: 수 있는)?) "
    r"(?:기록|자료|문서|근거)[이가] 없(?:다|습니다)"
)
_PERSON_TASK = re.compile(
    r"(?<![가-힣])(그림|일러스트|삽화|작화|글|글씨|문안|문구|글귀)[을를은는] ([가-힣]{2,6})[이가] "
    r"(?=(?:(?:직접|혼자|단독으로) )?(?:완성|제작|맡|만들|그렸|썼|작성))"
)


def creator_relation(request, statement):
    """One name cannot be transferred between two independently assigned tasks."""
    wanted = _PERSON_TASK.findall(request)
    if len(wanted) != 1:
        return None
    role, name = wanted[0]
    artwork = {"그림", "삽화", "작화", "일러스트"}
    observed = [who for task, who in _PERSON_TASK.findall(statement) if (task in artwork) == (role in artwork)]
    if len(observed) == 1:
        return "same" if name == observed[0] else "different"


def missing_credit(asked, row, body):
    """Distinguish a named missing record from general non-coverage."""
    if (not (mark := _CREDIT_TITLE.match(row.text))
            or len(_WORK_MARK.findall(row.text)) != 2):
        return None
    asked = asked.strip().removeprefix("의 ")
    statement = row.text[mark.end():].strip().removeprefix("의 ")
    role = _OPEN_ROLE.match(asked)
    unknown = _UNKNOWN_CREDIT.match(statement)
    if role and unknown and role[1] == unknown[1]:
        return "named_role", None
    field = _ASK_FIELD.match(asked)
    missing = _NO_RECORD.fullmatch(statement)
    if field and missing and field[1] == missing[1]:
        # The explicit limit is useful on an open lookup. Only the original
        # title is an index key. The missing value is never counted as given.
        marks = list(_WORK_MARK.finditer(body, row.start, row.end))
        if len(marks) != 2:
            return None
        left, right = marks
        return "record_limit", (left.start(), right.end())


def _previous_title(body, previous, row, target, role):
    # The title identifies the subject. Do not quote an owner as the artist
    # or splice a title into the next sentence.
    if ("\n" in body[previous.end:row.start] or previous.text.startswith("#")
            or len(previous.text) > 400 or role in {"소장자", "기증자"}):
        return None
    credits = _assignments(previous.text)
    if len(credits) != 1 or credits[0][0] != target or credits[0][1].role not in {"소장자", "기증자"}:
        return None
    marks = list(_WORK_MARK.finditer(body, previous.start, previous.end))
    if len(marks) == 2:
        return marks[0].start(), marks[1].end()


def credit_occurrence(query, body, entries, alignment, fits):
    """Identify a unique title/role assignment and its original subject context."""
    if (len(_WORK_MARK.findall(query)) != 2 or not (work := _CREDIT_TITLE.search(query))
            or _WORK_DELIMITERS.get(work[1]) != work[3]):
        return None
    question = _OPEN_ROLE.match(query[work.end():].strip())
    if len(_OPEN_ROLE.findall(query)) > 1:
        return None
    role = _ROLE_NAMES.get(question[1], question[1]) if question else None
    target = work[2].replace(" ", "")
    hits, context, previous = [], None, None
    for idx, row in entries:
        if len(hits) > 1:
            return None
        prior, previous = previous, row
        if row.text.startswith("#") or len(row.text) > 400 or re.search(r"[?？]", row.text):
            continue
        if (question and (unknown := _UNKNOWN_CREDIT.match(row.text))
                and _ROLE_NAMES.get(unknown[1], unknown[1]) == role):
            if idx and (title := _previous_title(body, prior, row, target, role)):
                context = title
                hits.append((idx, prior, row))
            continue
        if (not (title := _CREDIT_TITLE.search(row.text)) or title[2].replace(" ", "") != target
                or _WORK_DELIMITERS.get(title[1]) != title[3] or len(_WORK_MARK.findall(row.text)) != 2):
            continue
        if alignment.get("refutation_sense_negation"):
            if any(kind == "sense_negation" for _, _, kind in denied_spans(row.text)):
                hits.append((idx, prior, row))
        elif question:
            unknown = _UNKNOWN_CREDIT.match(row.text[title.end():].strip().removeprefix("의 "))
            if (unknown and _ROLE_NAMES.get(unknown[1], unknown[1]) == role
                    or any(t == target and c.role == role for t, c in _assignments(row.text))):
                hits.append((idx, prior, row))
        elif alignment.get("work_condition") and work_evidence(query, row.text).bound:
            hits.append((idx, prior, row))
    if len(hits) != 1 or not context and fits and len(_WORK_MARK.findall(body)) <= 2:
        return None
    # An additive role question ("작가도") may depend on two adjacent,
    # explicitly labelled media of the same title. Keep that comparison
    # together, without admitting a different work or a different role.
    comparison = False
    idx, prior, current = hits[0]
    if prior and (alignment.get("work_credit") or "").endswith("도"):
        if "\n" not in body[prior.end:current.start] and len(prior.text) <= 400:
            a, b = _assignments(prior.text), _assignments(current.text)
            if len(a) == len(b) == 1 and a[0][0] == b[0][0] == target:
                left, right = a[0][1], b[0][1]
                comparison = left.role == right.role and None not in (left.kind, right.kind) and left.kind != right.kind
    return idx, context, comparison


def multiple_roles(query: str) -> bool:
    """A second labelled credit need not repeat the interrogative."""
    labels = _ROLE_LABEL.findall(_CREDIT_TITLE.sub(" ", query))
    return len({_ROLE_NAMES.get(role, role) for role in labels}) > 1


def author_lookup(query):
    """An open author question can use a literary attribution as a lead."""
    work = _CREDIT_TITLE.match(query)
    if not work or not QUOTE.search(query):
        return False
    tail = query[work.end():].strip().removeprefix("의 ")
    authors = {"저자", "작가", "글쓴이", "지은이"}
    if not (role := _OPEN_ROLE.search(tail)) or role[1] not in authors:
        return False
    # Allow synonymous labels, not a different edition, medium or role.
    prefix = re.sub(r"(?:나| 또는)$", "", tail[:role.start()].strip())
    return (not prefix or prefix in authors) and set(_CREDIT_REFERENCE.findall(tail)) <= authors


def literary_attribution(sentence):
    """Read an initial possessive only when a genre identifies the relation."""
    mark = _TITLE.search(sentence)
    if (not mark or len(_WORK_MARK.findall(sentence)) != 2 or not _ENDING.search(sentence)
            or _CAUTION.search(sentence) or _DISPUTED.search(sentence)):
        return False
    prefix = re.sub(r"[장중단]편소설 $", "소설 ", sentence[:mark.start()])
    writer = _prefix(prefix)
    return bool(writer and writer.role != "그림" and not _CREDIT_REFERENCE.fullmatch(writer.name)
                and writer.kind in {"소설", "소설집", "시집", "수필집", "저서"})


def _open_role_evidence(query: str, body: str) -> WorkEvidence:
    """Keep an unknown answer. Withhold only fully parsed, other-role credits."""
    if (len(body) > 64_000 or len(query) > 240 or not QUOTE.search(query)
            or len(_WORK_MARK.findall(query)) != 2 or not (work := _CREDIT_TITLE.search(query))
            or _WORK_DELIMITERS.get(work[1]) != work[3] or multiple_roles(query)
            or not (question := _OPEN_ROLE.match(query[work.end():].strip()))):
        return WorkEvidence()
    role = _ROLE_NAMES.get(question[1], question[1])
    if role not in {"그림", "글", "옮긴이", "작가"}:
        return WorkEvidence()
    title = work[2].replace(" ", "")
    kind = query[:work.start()].strip().rpartition(" ")[-1]
    found = answer = False
    for sentence in prose(unicodedata.normalize("NFC", body)):
        if not _WORK_MARK.search(sentence):
            if _CREDIT_REFERENCE.search(sentence) or re.search("그렸|썼|번역|옮겼|미상|불명", sentence):
                return WorkEvidence()  # Possible follow-up or qualification.
            continue
        if title not in sentence.replace(" ", ""):
            continue
        if len(sentence) > 400 or _CAUTION.search(sentence) or not (credits := _assignments(sentence)):
            return WorkEvidence()
        for other, credit in credits:
            if title != other:
                continue
            if kind in _KINDS and kind != credit.kind:
                return WorkEvidence()
            if role == credit.role:
                answer = True
            elif "작가" in {role, credit.role} and credit.role not in {"소장자", "기증자"}:
                return WorkEvidence()  # This generic role can include author or illustrator.
            found = True
    return WorkEvidence(bound=answer if found else None)


def protected_work_title(query, source, body, checking):
    """Separate the need for a visible quote from a missing title assignment."""
    query = " ".join(unicodedata.normalize("NFC", query).split())
    html = re.search(r"(?<!\\)<[/!A-Za-z][^<>]*>", source)
    if (len(query) <= 240 and len(_WORK_MARK.findall(query)) == 2
            and (mark := _CREDIT_TITLE.search(query)) and _WORK_DELIMITERS.get(mark[1]) == mark[3]
            and (checking or (html or QUOTE.search(query)) and _CREDIT_REFERENCE.search(query) or _requested(query))):
        target = mark[2].replace(" ", "")

        def mentions(text):
            compact = "".join(unicodedata.normalize("NFC", text).split())
            return sum(compact.count(a + target + b) for a, b in _WORK_DELIMITERS.items())

        source_mentions = mentions(source)
        # A field or an assertion in a table need not be a work title.
        # Allow that reading only when the visible tables account for all
        # excluded non-whitespace. A hidden neighbour can also match the claim.
        if checking and html and not source_mentions and not (_CREDIT_REFERENCE.search(query) or _requested(query)):
            from .query_intent import _mask_ranges, _parsed_tables

            tables = _parsed_tables(source)
            if tables and all(t.rows and not t.withheld and not t.quoted for t in tables):
                spans = sorted(t.span for t in tables)
                if _mask_ranges(source, spans).split() == _mask_ranges(body, spans).split():
                    return None
        omitted = source_mentions > mentions(body)
        if html or omitted:
            return target, omitted


def work_evidence(query: str, body: str, *, headings: tuple[str, ...] = ()) -> WorkEvidence:
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if not _WORK_MARK.search(query) or _CAUTION.search(query):
        return WorkEvidence()
    if _OPEN_ROLE.search(query):
        return _open_role_evidence(query, body)
    if _DISPUTED.search(query):
        return WorkEvidence()
    # Only attach a follow-up quotation instruction referring back to the
    # reported fact. Keep ordinary questions and unrelated sentences separate.
    parts = STATEMENTS.split(query)
    if (len(parts) == 2 and parts[0].endswith(("?", "？"))
            and _FOLLOWUP.match(parts[1]) and QUOTE.search(parts[1])):
        query = parts[0][:-1] + " " + parts[1]
    if len(query) <= 240:
        attribute = attribute_evidence(query, body, headings)
        if attribute.conflict or attribute.bound is not None:
            return attribute
        # Reuse the single-assertion and open-question checks for -임을 and
        # -을 …(으)로. Only the local parse changes, never the quoted text.
        report = _DECLARATION.sub(r"\1이라고", query) if "로 " in query else query
        if "임을 " in report:
            report = _NOMINAL.sub(r"\1이라고 ", report)
        claim = asserted_quote(report)
        if (not claim and not _OPEN.search(report) and (short := _REPORT.fullmatch(report))
                and re.search(r"따 *[줘주]", short[2])):
            claim = short[1]
        if claim:
            if _MORE_THAN_CREDIT.search(report.partition(claim)[2]):
                return WorkEvidence()
            return _declared_evidence(claim, body)
        if (not STATEMENTS.search(report) and not _OPEN.search(report)
                and not report.endswith(("?", "？"))
                and (framed := _CLAIM_FRAMING.search(report)) and QUOTE.search(framed["tail"])):
            prefix = report[:framed.start("claim")]
            claim_text = framed["claim"]
            # Inspect the token immediately before the marked title in the original
            # report so long/short unclassified lead words cannot bypass the guard.
            mark_m = _WORK_MARK.search(claim_text)
            if not mark_m:
                return WorkEvidence()
            mark_abs = framed.start("claim") + mark_m.start()
            before_mark = report[:mark_abs]
            before_stripped = before_mark.rstrip()
            if before_stripped and before_stripped[-1] not in ",，.!?。！？\n":
                prev_tok = before_stripped.rsplit(None, 1)[-1]
                if prev_tok not in _KINDS and not prev_tok.endswith(("에", "에서", "에는")):
                    return WorkEvidence()
                if mark_m.start() > 0:
                    lead_word, sep, rest = claim_text.partition(" ")
                    if lead_word not in _KINDS:
                        prefix = report[:mark_abs]
                        claim_text = claim_text[mark_m.start():]
            if (not _WORK_MARK.search(prefix)
                    and not _MORE_THAN_CREDIT.search(framed["tail"]) and not _DISPUTED.search(framed["tail"])
                    and not re.search(
                        r"만약|만일|예시|예문|예를\s*들|예컨대|가령|이를테면|"
                        r"사실이?(?:라면|면)|맞(?:다면|으면)|정확하(?:다면|면)|확실하(?:다면|면)|"
                        r"그렇다면|진짜(?:라면|면)|참이?(?:라면|면)|가정|소문|루머|혹시",
                        prefix + " " + framed["tail"],
                    )
                    and not _MORE_THAN_CREDIT.search(prefix) and not _CAUTION.search(prefix)):
                # Reuse the same single-assignment parser for conversational framing
                # such as "『책』의 그림을 A가 그렸다고 쓸 건데, ... 인용해 줘."
                return _declared_evidence(claim_text, body)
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
