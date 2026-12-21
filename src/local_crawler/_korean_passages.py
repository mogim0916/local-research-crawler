"""Choose a complete, source-local statement for one Korean reading request.

These are offsets into the original source. A matching subject can identify a
useful lead even when its requested field belongs only to a different subject.
The existing document and section checks still decide eligibility.
"""

import re
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from typing import NamedTuple
from unicodedata import normalize

from ._korean_activity import (
    _CLOCK, _DEADLINE_BODY_RE, _DEADLINE_QUERY_RE, _DEADLINE_SOURCE_LEAD, _LABEL_DEADLINE_KIND,
    _HOURS, _LABEL_DEADLINE_BODY_RE, _NAMED_DEADLINE, _NOTICE_LEAD, _RAIN, _VERB, _WEEKDAY, _is_org_name,
    _local_source, _minutes, _notices, _rain_notice, _request_source, _separate_deadline, _time_field,
)
from ._korean_claim import (
    COPULA, EVENT_CHECK, NEGATED, STATEMENTS, _ELIG_BODY_CLAIM, _ELIG_CLAIM, _ELIG_CLAUSE_COND,
    _ELIG_NEG_BODY_PAT, _ELIG_POS_BODY_PAT, _ELIG_SOURCE_LEAD, _ELIG_VENUE, _REPORT,
    _TICKET_LEAD, _eligibility_polarity, _separate_eligibility, event_quote_claim, ticket_request,
    ticket_rule,
)
from ._korean_institution import _WORK_DELIMITERS, _WORK_MARK
from ._korean_work_credit import (
    _CREDIT_REFERENCE, _CREDIT_TITLE, _OPEN_ROLE, creator_relation, credit_occurrence, literary_attribution,
    missing_credit, multiple_roles,
)
from ._korean_work_facts import REVISION_LEAD
from .query_language import _QUOTE_PARTICLES


class Passage(NamedTuple):
    start: int
    end: int
    unbound: bool = False
    title: tuple[int, int] | None = None
    implicit_subject: bool = False
    withhold: bool = False
    ranked: bool = False
    local_match: str | None = None
    scoped: bool = False


class _Sentence(NamedTuple):
    start: int
    end: int
    text: str
    heading: str = ""
    protected: bool = False
    heading_start: int | None = None
    link: str | None = None
    update: int | None = None
    update_end: int | None = None


_MARKUP = re.compile(r"[|\x00\[\]<>\x60]|^ {0,3}(?:~{3}|===|---)|^(?: {4}|\t)", re.M)
_NUMERIC_TILDE = re.compile(r"(?<=\d)[ \t]*\\?~[ \t]*(?=\d)")
_STRUCTURED = re.compile(r"\x00|(?<!\\)</?[a-zA-Z!][^\n>]{0,256}>|^(?: {4}|\t| {0,3}>)", re.M)
_ESCAPED_LEAD = re.compile(r"^(?:\\[\\*_])*\\(?:>(?= )|<[가-힣][가-힣0-9 ]{0,100}\\?>)")
_JOINT = re.compile(r"(?<!\w)([가-힣]{2,16})(?:[과와] | 및 )([가-힣]{2,16})[은는이가도만을를](?!\w)")
_MULTI = re.compile(r"비교|대조|차이|각각|모두|둘 다|또는|말고|제외| 및 ")
_CHECK_ONE = re.compile(r"(?:원문[과와]|기록[과와]|자료[과와]|맞는지|사실인지) (?:비교|대조)")
_OPEN_DEADLINE = re.compile(
    r"^([가-힣0-9 ]{2,40}?)(?:[은는이가] (?:몇 *시|언제)에? 마감|"
    r" 마감(?: *시[각간])?[은는이가]? (?:몇 *시|언제))"
)
_FOLLOWUP = re.compile(
    r"^(?:단[ ,，]|다만|예외|참고|주의|유의|하지만|그러나|※|정정|수정|변경|이[는 ]|위 |앞서 |해당 |"
    r"기존 |이전 |종전 |앞선 |실제로? |잘못|바로잡|정확히|보호자|부모|선착순|사전 [등예]|"
    r"(?:당초|현재|지금은) (?:주제|장소)|"
    r"(?:매주 )?(?:[월화수목금토일]요일|주말|평일|공휴일)(?:에만|에는|만) )"
    r"|에 한해|경우에[는만]|연장합|사실과 다[르릅]"
)
_EXCEPTION = re.compile(r"^(?:예외(?:로|는|[:,：])|다만|단[,， ])")
_TRANSITION = re.compile(
    r"^(?:(?:실제로?|현재|지금)는?|예외[로는]|다만|그러나|(?:그렇|하)지만|이번|기존|이전|종전|해당)[,，]? +"
)
_EVENT_REFERENCE = re.compile(
    r"(?<!\w)(?:(?:이|그|해당|이번|본|모든|전체) )?(행사|일정|프로그램)[은는이가을를] "
)
_REVISION = re.compile(
    r"(?:정정|수정|변경|철회|취소|무효|폐기)(?:했|됐|되었|하였|합|됩|입|이다)|바뀌었|바로잡|"
    r"^(?:변경 후|정정|수정|바뀐|최신|최종|실제|현재|현행|지금|정확한|다시 확인|"
    r"새 (?:[가-힣]{2,10} )?(?:시각|시간|수치|인원|금액|요금|일정|날짜))"
)
_EARLIER = re.compile(
    r"(?:이전|기존|지난|초기|옛|당초|과거|종전) (?:공지|공고|자료|안내|게시|발표|표기|기록)|"
    r"효력 (?:종료|상실|만료)|초안|이전 판|(?:변경|정정|수정|개정) 전|잘못[된 ]|착오|오류|오탈자|오표기|"
    r"(?<![가-힣])(?:구판|오자|오보|오기)(?! 전)"
)
_CURRENT_LABEL = re.compile(r"(?:현재|현행|변경 후) (?:규정|기준|방침|조건)")
_EDIT_LABEL = re.compile(r"(?:(?:[가-힣]{1,8} )?(?:내용|표기|기록|공지|안내)[을를]? )?(?:바로잡습니다|[정수]정합니다)")
_NEGATED_EVENT = re.compile(
    rf"(?:열리?|(?:{_VERB}|운행|운영|개설|실시|마련|개장)[하되])지 않|"
    r"(?:예정|계획|일정|행사|사실|자체|[한린연] (?:적|일))[이가은는]? (?:(?:전혀|아예) )?없"
)
_DATE_FIELD = re.compile(r"마감|발행|예약|접수|신청|등록|끝[낸난내납나]")
_LIMITED_FEE = re.compile(r"[가-힣]만 |[가-힣]에 한|비회원|미가입|미등록|그 외|그 밖")
_KIND = re.compile(r"(.{2,36}) (" + _LABEL_DEADLINE_KIND + r")")
_FEE_QUESTION = re.compile(
    r"(?<!\w)(주간|야간|낮|밤) ([가-힣0-9 ]{1,30}?)(?: (?:관람|입장|이용))?[은는이가] (?:무료|유료)"
)
_OTHER = {"주간": "야간", "야간": "주간", "낮": "밤", "밤": "낮"}
_FEE = re.compile(r"무료|유료|요금|입장료|관람료|이용료|가격|면제|할인|[0-9][0-9,]{0,16}[천만]? *원")
_DAY_QUESTION = re.compile(
    r" ([가-힣0-9 ]{2,40}?)[은는이가의] (?:장소[는가]? )?"
    r"(몇 *시|언제|어디|열리(?:는지|나요|니|냐)|진행하(?:는지|나요))(?:에? (시작|종료|출발|집결|집합))?"
)
_CLOSED = re.compile(r"(?:정기 )?휴[관장무점](?:입니다|이다|합니다|한다)?$")
_DISRUPTION = r"취소|연기|중단|휴[관장무]"
_UNAVAILABLE = re.compile(
    rf"(?:{_DISRUPTION}|미정|미확정)(?:입니다|이?다|[합됩]니다|[한된]다|(?:됐|되었|했)(?:습니다|다))?$"
    r"|(?:열리지|진행하지) 않(?:습니다|는다)$"
)
_FEE_LABEL = re.compile(r"^(?:관람료|입장료|요금|이용료)[은는이가:： ]")
_TIME_LABEL = re.compile(r"(시작|종료|출발|집결|집합) 시[각간][은는이가] (?:"
                         + _CLOCK.pattern + r")(?:입니다|이다)?")
_END = re.compile(STATEMENTS.pattern + r"|\Z")
_BOUNDARY = re.compile(r"\n[ \t\r]*\n")
_DELIMITER = re.compile(r"""\\[^\n]|\x60+|~{2,}|[〈〉《》「」『』‘’“”«»"]|(?<![A-Za-z])'|'(?![A-Za-z])|\n[ \t\r]*\n""")
_FORWARD = r"(?:[-*※•] |\*\*|__)?(?:다음|아래)(?:의)?(?: [가-힣]{1,10}){0,2}[은는이가] "
_EXAMPLE = re.compile(r"^(" + _FORWARD + r"(?:[가-힣]{2,8} )?)?(?:예시|예문|작성 예|가상 사례|가정해|예를 들|예컨대|가령)")


class _Expired(Exception):
    """No partial set of candidates can establish a unique answer."""


def _checked(items, expired):
    for idx, item in enumerate(items):
        if expired and not idx % 32 and expired():
            raise _Expired
        yield idx, item


def _norm(text):
    return " ".join(normalize("NFC", text).split())


def _topic(subject):
    # Spaces may vary inside a name. A topic or subject particle still has
    # to end a word, so a longer programme name cannot lend its predicate.
    return re.compile(" ?".join(map(re.escape, subject)) + r"[은는이가도] ")


def _protected_ranges(body, expired, *, nested_titles=False):
    """Track inline delimiters across sentences. Quoted titles remain ordinary text."""
    closing = ""
    start, code, fence = 0, False, False
    for _, token in _checked(_DELIMITER.finditer(body), expired):
        mark = token[0]
        if mark.startswith("\\"):
            continue
        if closing:
            if mark == closing or (fence and mark.startswith(closing)) or (mark.startswith("\n") and not fence):
                if (code or STATEMENTS.search(body, start, token.start())
                        or nested_titles and _WORK_MARK.search(body, start + 1, token.start())):
                    yield start, token.end()
                closing = ""
        elif not mark.startswith("\n") and mark not in "〉》」』’”»":
            start = token.start()
            code = mark[0] in "\x60~"
            fence = code and len(mark) >= 3
            closing = _WORK_DELIMITERS.get(mark, "»" if mark == "«" else mark)
    if closing and (code or STATEMENTS.search(body, start)):
        yield start, len(body)


def _sentences(body, expired=None):
    # Cache only local relations. Every occurrence keeps its original offsets.
    connected = lru_cache(maxsize=32)(_connection)
    spans = _protected_ranges(body, expired)
    span = next(spans, None)
    left, previous = 0, None
    heading = ""
    heading_start = None
    example = next_example = False
    for _, split in _checked(_END.finditer(body), expired):
        if raw := body[left:split.start()].strip():
            start = body.index(raw, left, split.start())
            end = start + len(raw)
            text = _norm(raw).rstrip(".。!")
            while span and span[1] <= start:
                span = next(spans, None)
            protected = bool(span and span[0] < end)
            if not protected and _CURRENT_LABEL.fullmatch(text) and "\n" not in split[0] and split.end() < len(body):
                continue  # Read the new rule's own subject before linking to the older notice.
            joined = previous is not None and not _BOUNDARY.search(body, previous.end, start)
            is_heading = not protected and text.startswith("#")
            if is_heading:
                heading = text.lstrip("# ") if len(text) <= 240 else ""
                joined = False
            label = _EXAMPLE.match(text)
            example = (joined and example) or (not is_heading and next_example) or bool(label)
            next_example = bool(label and label[1])
            guarded = protected or example or bool(_EXAMPLE.match(heading))
            row = _Sentence(start, end, text, heading, guarded, heading_start)
            if previous and not (is_heading or guarded or previous.protected or previous.text.startswith("#")):
                if link := connected(previous.text, text, previous.link, joined):
                    row = row._replace(link=link)
            yield row
            heading_start = start if is_heading else None
            previous = row
        left = split.end()


def _connection(a, b, prior_link, joined):
    """Link literal notices and ranked prose by the same original boundaries."""
    a = a.rstrip("*_ .。!")
    if joined and b.startswith(("|", "[")):
        return "note"
    b = b.removeprefix("- ").strip("*_")
    old = prior_link == "label" or _EARLIER.search(a)
    historical = _EARLIER.search(b)
    # A forward verdict cannot retract the preceding assertion.
    if _FORWARD_DENIAL.match(b):
        return None
    if _FORWARD_DENIAL.match(a):
        return "label"
    # A correction or qualification can take the preceding value or name as its topic.
    if b[:1].isdigit() or historical:
        value = COPULA.sub("", a.rpartition(" ")[2])
        if len(value) >= 2 and b.startswith(value) and re.match(r"(?:[은는이가]|이?라는) ", b[len(value):]):
            return "update"
    if prior_link == "edit" and (joined or _DATE_FIELD.search(b) or _AMOUNT.search(b) or _CLOCK.search(b)):
        return "update"
    if _EDIT_LABEL.fullmatch(b):
        return "edit"
    if old and joined and not prior_link and len(a) <= 40 and not re.search(r"\d|[〈《「『]", a):
        return "label"
    edit = _REVISION.search(b)
    event_denial = _NEGATED_EVENT.search(b) or _UNAVAILABLE.search(b)
    denial = event_denial or _NEGATIVE_END.search(b) or old and NEGATED.search(b)
    if joined and _FOLLOWUP.search(b) and not edit and (not denial or _EXCEPTION.match(b)):
        return "note"
    revision = edit or denial or _CHANGE.search(b)
    fee = _FEE.search(a) and _FEE.search(b) and (_LIMITED_FEE.search(a) or _LIMITED_FEE.search(b))
    exception = _EXCEPTION.match(b)
    if not (revision or fee or old or exception or _UNSET.search(b) or historical):
        return None
    reference = _TRANSITION.match(b) or re.search(
        r"^(?:[이그](?: |날)|이는 |위 |앞의 |단[, ]|실제|정정[:：]|다시 확인)|(?<!\w)해당 ", b)
    if not revision and historical and not reference:
        return None  # A historical quotation can also follow the current answer.
    # A discourse marker before a bare facility noun is not its name.
    left, right = _dimensions(_TRANSITION.sub("", a)), _dimensions(_TRANSITION.sub("", b))
    if any(right[k] and not right[k].issubset(left[k]) for k in ("institution", "class", "district")):
        return None
    if not (old and revision) and any(right[k] - left[k] for k in ("요일", "년", "period", "session", "round")):
        return None
    la, lb = _SUBJECT.search(a), _SUBJECT.search(b)
    if (la and lb and la[2] != lb[2]) or _different_classes(a, b):
        return None
    if (sa := _slots(a)) and (sb := _slots(b)) and sa.isdisjoint(sb):
        return None
    if (event_denial and _CLOCK.search(a) and left["institution"] == right["institution"]
            and not _WITHDRAWN.search(b)):
        # A replacement event must be independently named. A reference to
        # this event or to the entire programme still qualifies the schedule.
        earlier, later = _STATE_TOPIC.findall(a), _STATE_TOPIC.findall(b)
        generic = _EVENT_REFERENCE.search(b)
        if (generic and (not later or generic[1] == later[-1] or generic[0].endswith(("을 ", "를 ")))
                and _words(_TRANSITION.sub("", b[:generic.start()])) <= _words(a)):
            reference = True
        elif earlier and later and earlier[-1] not in b and later[-1] not in a:
            return None
    amount = _AMOUNT.search(a)
    same_value_type = (amount and _AMOUNT.search(b) and _amounts(a).keys() & _amounts(b).keys()
                       or _CLOCK.search(a) and _CLOCK.search(b))
    if (exception and not joined or joined and prior_link == "update" and (
            denial or old and not lb and (same_value_type or _CREDIT_REFERENCE.match(b)))
            or "잠정" in left["status"] and "최종" in right["status"]):
        return "update"
    if joined and fee and not revision:
        return "note"
    if (_MONTH_DAY.search(a) and not (denial or same_value_type or _MONTH_DAY.search(b)
                                     or _DATE_FIELD.search(b) or historical or _UNSET.search(b))):
        return None
    shared = _words(a) & _words(b)
    related = len(shared) >= 2 or (la and lb) or (denial and shared and not _INSTITUTION.search(b))
    if (old and _MONTH_DAY.search(a) and _NEGATED_EVENT.match(b)
            and not (la or lb or _CALENDAR.search(b) or _AMOUNT.search(b) or _CLOCK.search(b))):
        return "update"  # An explicitly outdated date and its undated denial are only a joint lead.
    if not (related or reference or edit and (same_value_type or joined and not amount) or old and _MONTH_DAY.search(b)
            or revision and (_DATE_FIELD.search(b) and _DATE_FIELD.search(a) or re.search(r"모든 일정|전면 취소", b))):
        return None
    return "update" if revision or old or historical else "note"


def _one(rows, hits, *, unbound=False, title=None, include_label=False, implicit_subject=False):
    # Multiple independent reports (including contradictory timings) cannot
    # be resolved by choosing the first occurrence or the more literal value.
    adjacent_dispute = unbound and len(hits) == 2 and hits[1] == hits[0] + 1
    if len(hits) != 1 and not adjacent_dispute:
        return None
    start, end = hits[0], hits[-1]
    if start and (include_label or rows[start].link == "label"):
        start -= 1
    while end + 1 < len(rows) and rows[end + 1].link:
        end += 1
        unbound |= rows[end].link == "update"
    return Passage(rows[start].start, rows[end].end, unbound, title, implicit_subject or bool(title))


def _deadline(query, body, rows, fits, expired):
    claim = event_quote_claim(query)
    question = _OPEN_DEADLINE.match(query)
    wanted = _DEADLINE_QUERY_RE.match(query) or _DEADLINE_BODY_RE.fullmatch(claim or "")
    if question:
        event = question[1]
    elif (wanted and len(_CLOCK.findall(query)) == 1
          and (claim or EVENT_CHECK.search(query) or query[wanted.end():].startswith(("인가요", "입니까")))):
        event = wanted["event"]
    else:
        return None
    event = _DEADLINE_SOURCE_LEAD.sub("", event)
    org, _, rest = event.partition(" ")
    if _is_org_name(org):
        event = rest
    else:
        org = None
    if not (named := _KIND.fullmatch(event)):
        return None
    subject = named[1].replace(" ", "")
    topic = _topic(subject)
    key = subject + named[2]
    direct, context = [], []
    other = include_label = different_clock = False
    for idx, row in _checked(rows, expired):
        publisher, text = _local_source(row.text, org)
        if org and publisher and publisher != org:
            continue
        compact = text.replace(" ", "")
        if text.startswith("#") or direct and idx == direct[-1] + 1 and row.link:
            continue
        if "마감" not in text:
            if topic.match(text):
                context.append(idx)
            continue
        record = _DEADLINE_BODY_RE.fullmatch(text) or _NAMED_DEADLINE.fullmatch(text)
        label = _LABEL_DEADLINE_BODY_RE.fullmatch(text)
        if record:
            seen, clock = record["event"].replace(" ", ""), record["clock"]
        elif label:
            seen = label["kind"] or label["kind_ws"]
            clock = label["clock"] or label["clock_ws"]
        else:
            if subject in compact or _CLOCK.search(text):
                return None  # possible qualification or an omitted subject
            continue
        if seen == named[2]:
            # A bare action may inherit an immediately preceding class heading
            # or topic in the very same paragraph. Retain both in the quote.
            if not idx or not (rows[idx - 1].text.lstrip("# ").replace(" ", "") == subject
                    or context and context[-1] == idx - 1 and "\n" not in body[rows[idx - 1].end:row.start]):
                return None
            seen, include_label = key, True
        if seen == key:
            if wanted and wanted["month"] and (
                    not record or (wanted["month"], wanted["day"]) != (record["month"], record["day"])):
                return None
            if claim and wanted and _minutes(wanted["clock"]).isdisjoint(_minutes(clock)):
                different_clock = True
            direct.append(idx)
        elif _separate_deadline(key, seen):
            other = True
        elif subject in seen:
            return None
    if direct:
        if different_clock and len(direct) > 1:
            return _one(rows, direct, unbound=True, include_label=include_label)
        if not different_clock and (other or not fits):
            return _one(rows, direct, include_label=include_label)
        return None
    if other:
        return _one(rows, context, unbound=True)


def _period_fee(query, body, rows, wanted, expired):
    if not (event_quote_claim(query) or EVENT_CHECK.search(query) or re.search("[?？]", query)):
        return None
    period, topic = wanted.groups()
    other = _OTHER[period]
    if other in query.split():
        return None
    label = re.compile(
        rf"(?<!\w)({period}|{other}) {re.escape(topic)}(?:의? (?:관람료?|입장료?|이용료?|요금))?[은는이가] "
    )
    direct, context, competing = [], [], False
    include_label = False
    for idx, row in _checked(rows, expired):
        if row.text.startswith("#") or not (observed := label.search(row.text)):
            continue
        if observed.start() and row.text[:observed.start()] != query[:wanted.start()]:
            continue
        if len(label.findall(row.text)) != 1:
            return None
        has_price = bool(_FEE.search(row.text))
        if observed[1] == period:
            if (not has_price and idx + 1 < len(rows)
                    and _FEE_LABEL.match(rows[idx + 1].text.removeprefix(period + " "))
                    and "\n" not in body[row.end:rows[idx + 1].start]):
                direct.append(idx + 1)
                include_label = True
            else:
                (direct if has_price else context).append(idx)
        elif has_price:
            competing = True
    if competing:
        return _one(rows, direct or context, unbound=not direct, include_label=include_label)


def _weekday(query, body, rows, expired):
    day = _WEEKDAY.search(query)
    if (not day or query.count("요일") != 1 or _CLOCK.search(query)
            or not (question := _DAY_QUESTION.match(query, day.end()))):
        return None
    event = question[1].replace(" ", "")
    topic = _topic(event)
    field = _time_field(question[3]) if question[3] else None
    closed, hits = [], []
    include_label = False
    heading = ""
    for idx, row in _checked(rows, expired):
        if row.text.startswith("#"):
            heading = row.text.replace(" ", "")
            continue
        if day[1] not in row.text or row.text.count("요일") != 1:
            continue
        if observed := _WEEKDAY.match(row.text):
            tail = row.text[observed.end():].strip()
            if _CLOSED.fullmatch(tail) and (
                    event in heading or idx and event in rows[idx - 1].text.replace(" ", "")):
                closed.append(idx)
                continue
            if topic.match(tail):
                if _UNAVAILABLE.search(tail):
                    hits.append(idx)
                    continue
                if (field and idx + 1 < len(rows) and "\n" not in body[row.end:rows[idx + 1].start]
                        and (label := _TIME_LABEL.fullmatch(rows[idx + 1].text))
                        and _time_field(label[1]) == field):
                    hits.append(idx + 1)
                    include_label = True
                    continue
        if any(n.day == day[1] and n.event == event and (n.field == field if field else
               n.field.endswith("장소" if question[2] == "어디" else "시각"))
               for n in _notices(row.text)):
            hits.append(idx)
    return _one(rows, hits + closed, include_label=include_label, implicit_subject=bool(closed))


def _eligibility(query, rows, expired):
    if not (claim := event_quote_claim(query)):
        return None
    claim = _ELIG_SOURCE_LEAD.sub("", claim)
    if venue := _ELIG_VENUE.match(claim):
        claim = claim[venue.end():]
    if not (wanted := _ELIG_CLAIM.fullmatch(claim)) or not (wanted["audience"] or wanted["channel"]):
        return None
    event = wanted["event"].replace(" ", "")
    day = _WEEKDAY.match(wanted["event"])
    direct, other = [], False
    for idx, row in _checked(rows, expired):
        if row.text.startswith("#") or not (seen := _ELIG_BODY_CLAIM.fullmatch(row.text)):
            continue
        if (_separate_eligibility(wanted, seen) or day and (other_day := _WEEKDAY.match(seen["event"]))
                and day[1] != other_day[1] and wanted["event"][day.end():] == seen["event"][other_day.end():]):
            other = True
        elif (seen["event"].replace(" ", "") == event
              and seen["audience"] == wanted["audience"] and seen["channel"] == wanted["channel"]
              and _eligibility_polarity(seen["predicate"]) == _eligibility_polarity(wanted["predicate"])):
            direct.append(idx)
        else:
            return None
    if other:
        return _one(rows, direct)


def _ticket_condition(query, body, scan, expired):
    """Match one conditional permission, even beside unrelated lists and tables."""
    direction = _only_request(query)
    wanted = ticket_request(query, direction)
    if not wanted or re.search(r"(?<!\\)</?[A-Za-z]|<!--(?![^\n]{0,256}-->)|^ {0,3}>", body, re.M):
        return None
    (subject, action, free), allowed = wanted
    expected = not allowed if direction == "refute" else allowed
    _, lead, local = subject.partition("에서 ")
    local = _TICKET_LEAD.sub("", local)
    rows = scan.sentences(body, expired)
    selected = None
    for idx, row in _checked(rows, expired):
        if action not in row.text or not (rule := ticket_rule(row.text)):
            continue
        (topic, operation, waived), permitted = rule
        if (action, free) != (operation, waived):
            continue
        # A title followed by 에서 may appear only in the request. The
        # opposite local rule can be kept as a lead, but cannot verify it.
        exact = subject == topic
        if not exact and not (lead and local == topic):
            continue
        before = rows[idx - 1].text if idx else ""
        context = row.heading + "\n" + before
        after = rows[idx + 1].text.lstrip("※·•- ") if idx + 1 < len(rows) else ""
        if (selected or row.protected or _MARKUP.search(row.text)
                or re.search(r"(?: {4}|\t {0,3})$", body[max(0, row.start - 4):row.start])
                or _EARLIER.search(context) or re.search(r"^(?:예전|예외|예시|앞선 |이전 )", context, re.M)
                or _FOLLOWUP.search(after) or _REVISION.search(after)):
            return None
        start = row.start
        if (not exact and row.text.lstrip("※ ").startswith("단,") and action in before
                and re.sub(r" (?:이전|이후|전|후)$", "", topic) in before
                and not rows[idx - 1].protected and not _MARKUP.search(before)):
            start = rows[idx - 1].start
        if permitted != expected:
            selected = Passage(start, row.end, unbound=True, withhold=exact, ranked=True, scoped=True)
        elif direction and _UNSET.search(row.text):
            # '확정 전' may identify a stage. Keep the actual rule for
            # checking without treating uncertain information as verified.
            selected = Passage(start, row.end, unbound=True, ranked=True, scoped=True)
        elif direction == "refute" and exact:
            selected = Passage(start, row.end, ranked=True, scoped=True)
        else:
            return None
    return selected


def _rain(query, body, rows, fits, expired):
    source, request = _request_source(query, normalize("NFC", body))
    claim = event_quote_claim(request)
    report = _REPORT.fullmatch(request) if EVENT_CHECK.search(request) else None
    wanted = _rain_notice(_NOTICE_LEAD.sub("", claim or (report[1] if report else "")))
    if not wanted or fits and sum(bool(_RAIN.search(row.text)) for row in rows) < 2:
        return None
    hits = []
    for idx, row in _checked(rows, expired):
        publisher, text = _local_source(row.text, source)
        if source and publisher and publisher != source:
            continue
        if (notice := _rain_notice(text)) and notice[0] == wanted[0]:
            if claim and notice[1] != wanted[1]:
                return None
            hits.append(idx)
    return _one(rows, hits)


def _literal_passage(plan, body, alignment, maximum, scan, expired):
    """Use only a unique, complete notice. Work checks require the document result."""
    query = _norm(plan.raw_query)
    if not plan.navigation_requested and re.search(r"환불|취소|입장", query):
        if "ticket" not in scan.notices:
            scan.notices["ticket"] = _ticket_condition(query, body, scan, expired)
        if scan.notices["ticket"]:
            return scan.notices["ticket"]
    fee = _FEE_QUESTION.search(query)
    work = _WORK_MARK.search(query)
    if work:
        if not alignment or not (_OPEN_ROLE.search(query) or alignment.get("work_condition")
                                 or alignment.get("refutation_sense_negation")):
            return None
    elif not fee and "마감" not in query:
        if alignment is None or not (_RAIN.search(query) or re.search(r"요일|참여|입장", query)):
            return None
    if plan.navigation_requested or _MULTI.search(query) or _STRUCTURED.search(body):
        return None
    fits = len(body) <= maximum
    # Only work credits depend on document-level findings. The other
    # notice readers depend on the budget solely through whether it fits.
    key = (fits, alignment.get("work_condition"), alignment.get("work_credit"),
           alignment.get("refutation_sense_negation")) if work else fits
    if key in scan.notices:
        return scan.notices[key]
    rows = scan.sentences(body, expired)
    if any(row.protected for row in rows):
        return None
    if work:
        credit = credit_occurrence(query, body, _checked(rows, expired), alignment, fits)
        result = _one(rows, [credit[0]], title=credit[1], include_label=credit[2]) if credit else None
    elif "마감" in query:
        result = _deadline(query, body, rows, fits, expired)
    elif fee:
        result = _period_fee(query, body, rows, fee, expired)
    elif _RAIN.search(query):
        result = _rain(query, body, rows, fits, expired)
    elif "참여" in query or "입장" in query:
        result = _eligibility(query, rows, expired)
    elif not fits or sum(row.text.count("요일") for row in rows) > 1:
        result = _weekday(query, body, rows, expired)
    else:
        result = None
    if result and _MARKUP.search(body, result.start, result.end):
        result = None
    scan.notices[key] = result
    return result


# A declarative sentence can be quoted inside a question about its truth.
# Keep the work title inside that statement, not the surrounding quotation.
_ASSERTION = re.compile(r"""[‘“"«']([^‘’“”"«»'\n]{4,180}다)[’”"»']""")
_SUBJECT = re.compile(r"([〈《「『])([^〈〉《》「」『』\n]{1,100})([〉》」』])")
# Only an explicit request to deny a claim. 부정 is also a noun, and
# 부정할 수 없는 근거 asks for supporting evidence.
_DENIAL_REQUEST = (
    r"(?:반박|(?<=[을를]\s)부[정인](?=해(?=\s*(?:주|줘|달|[.!?]|$))|하라|하는|할))"
    r"(?!할\s*(?:수\s*없|필요)|하는\s*(?:게|[가-힣]{1,12}[이가])\s*아[니님])"
    r"|틀렸음을\s*(?:보여|드러|알[리릴려]|입증|증명)"
)
_READING = re.compile(
    _DENIAL_REQUEST + r"|[?？]|궁금|알고 싶|알려|근거|인용|발췌|확인|정정|바로잡|주장|일치|뒷받침|지지하|"
    r"원문|구절|문장|대목|자료|누구|몇 |어디|어떻게|언제|맞[을는춰]|골라|뽑아|보여|찾아|입증|증명|증거"
)
_AGAINST = re.compile(
    _DENIAL_REQUEST + r"|반례|바로잡|정정할|반대되는|오류를 입증|잘못됐다고|사실과 다(?:르다면|를 때|른 경우)|"
    r"어긋나|뒤집|틀렸다면|[과와] 다른 (?:근거|기록|자료|증거)"
)
_ONLY = re.compile(r"지지하|뒷받침|근거만|입증|증명|증거를|(?:구절|문장|기록|대목|곳|부분|원문)만|일치하는|한해서")
_FORMAT_ONLY = re.compile(r"(?<!\w)(?:한|두|\d+) *(?:구절|문장|대목|부분)만")
_CHECK = re.compile(
    r"여부|맞[는을나아]|틀[리렸]|사실인|사실일|인지 |알고 싶|궁금|미정|미상|불확실|달라도|"
    r"누구|누가|언제|얼마|어디|어떻게|무엇|어느|몇|인가요|"
    r"(?:[가-힣]할|신청할|참여할|들어갈|빌릴) 수 (?:있|없)(?:나요|습니까)"
)
_PENDING = r"미정|미확정|미상|미집계|불명|확정 전|(?:논의|협의|조사|확인|조정|검토|측정) 중"
_UNSET = re.compile(
    _PENDING + r"|추후|아직.{0,25}(?:못|않|없|중)|(?:정하|확정[하되]|집계[하되]|확인되|알려지|밝혀지)지 않|"
    r"(?:알|확인할|판단할|특정할) 수 없|모른다|모릅니다|자료가? 없|기록(?:이? 없|하지 못)|"
    r"(?:공개하|산출하)지 않았|정하지 못|알아내지 못"
)
_STATE = re.compile(
    rf"(?<![가-힣])({_DISRUPTION}|{_PENDING}|확정|집계)(?: 상태)?"
    r"(?:입니다|이?다|[합됩]니다|[한된]다|(?:됐|되었|했|이었|였)(?:습니다|다)|"
    r"([이가] (?:아니(?:다|었다)?|아닙니다|아님)|[하되]지 않(?:습니다|는다|았(?:습니다|다))))?$"
    r"|(자료|기록)[이가]? (없|있)(?:음|다|습니다)(?:이다|입니다)?$"
)
_STATE_TOPIC = re.compile(r"(?<![가-힣])([가-힣]{2,20})(?: 수)?[은는이가] ")
_CHANGE = re.compile(r"아니라|아닌 |아니며|바로잡|정정|수정|철회|무효|변경|중단|취소|휴관|폐강|폐지")
_FIELD_LIST = re.compile(
    r"[ \t]*\r?\n\r?\n(?:- \*\*[^*\r\n]+\*\* [^\r\n]+\r?\n){2,}(?=\r?\n)"
)
_FIELD_REQUEST = re.compile(
    r"[은는이가을를]?(?:[?？]$| (?:어디|언제|누구|어느|무엇|뭐|얼마|몇 |알려|보여|찾아|궁금))"
)
_WITHDRAWN = re.compile(
    r"(?:이|위|기존|해당|종전|앞선) (?:공지|안내|내용|발표|일정|시간표|설명|기록)[은는이가을를] "
    r"(?:취소|무효|폐기|철회)(?:됐|되었|했|합|됩|입)(?:습니다|니다|다)$"
)
_VERDICT = (
    r"(?:아닙니다|아님|아니다|아니었다|(?:하|되|리)지 않(?:습니다|는다)|"
    r"(?:거짓말?|허위|사실무근|오보)(?:이?다|입니다)|사실과 다(?:르다|릅니다)|"
    r"(?:틀렸|잘못됐|잘못되었|맞지 않)(?:다|습니다))"
)
_NEGATIVE_END = re.compile(_VERDICT + "$")
_FORWARD_DENIAL = re.compile(_FORWARD + r"(?:사실[이가] )?" + _VERDICT + r"(?!\w)")
_REPORTED = re.compile(r"[라다]는 (?:주장|말|소문|보도|안내|기록|발표|정보|설명)[은는이가] (.+)$")
_VERIFIED_END = re.compile(r"(?:사실|진실)(?:이다|입니다)|맞(?:습니다|다)")
_PARTICLE = re.compile(r"(?:에서는|에서도|에게도|에게|에서|으로|에는|에도|부터|까지|보다|마다|[의은는이가을를에도만과와로])$")
_NOISE = frozenset("""
    원문 문장 자료 구절 대목 부분 주장 내용 해당 근거 다음 아래 거기 말이 안내 문구 확인 실제
    있어 있는 여부 모두 함께 보여 찾아 인용 기록 설명 알려 필요 그대로 알려줘 싶어 맞는지 비교
    대한 출처 같은 누구 사람 경우 전체 정말 올해 지금 어떤 알려주세요 알고 총수 이름
    오는 비가 오면 와도 있다 없다 않는다 오전 오후 야간 저녁 말보다 사용 가장 실적 모든 전원
    """.split())
_LABEL = re.compile(r"[가-힣]{2,40}")
_CALENDAR = re.compile(r"(?<!\d)(?:[12]\d{3}년|(?:1[012]|0?[1-9])월)|[월화수목금토일]요일|평일|공?휴일|주말")
_MONTH_DAY = re.compile(r"(?<!\d)(1[012]|0?[1-9]) *월 *(3[01]|[12]\d|0?[1-9]) *일")
_SHORT_DATE = re.compile(r"(?<![\w.])(1[012]|0[1-9])[./](3[01]|[12]\d|0[1-9])(?= [가-힣])")
_YEAR_ANSWER = re.compile(r"(.+[은는이가]) ([12]\d{3})년(?:이다|입니다)")
_INSTITUTION = re.compile(
    r"(?<!\w)((?:[국시도군구사공]립 )?[가-힣]{2,20} ?(?:도서관|자료실|박물관|미술관|기록관|과학관|기념관|회관|"
    r"학교|교육[관원]|문고|센터|연구[소원]|문화원|학당|재단|공방))"
    r"(?:에서는|에서|에는|[은는이가의에도])?(?!\w)"
)
_NAMED_SCOPE = ("institution", "월일", "session", "round")
_SCOPE = {
    "status": re.compile(r"최종|(?<!미)확정|잠정|임시|가집계|예비|추정|시범"),
    "language": re.compile(r"한국어|일본어|영어|중국어|독일어|프랑스어|원서"),
    "edition": re.compile(r"초판|개정판|보급판|기념판|합본|특별판|전자책|종이책"),
    "class": re.compile(r"(?<![가-힣])(?:[가-힣]{2,8}반|(?:유아|초등|중등|고등|대학|일반)부)(?=[은는이가의에을를 ]|$)"),
    "district": re.compile(r"(?<![가-힣])[가-힣]{2,12}(?:동|읍|군|구)(?=(?:의|에서|은|는|이|가)?(?!\w))"),
    "cohort": re.compile(r"예선|결선|단체|개인(?!가|지|데)|어르신|어린이|청소년|청년|성인|미성년|초등학생|중학생|고등학생|관객|출연자"),
    "period": re.compile(r"(?<![가-힣])(?:주간|낮|야간|심야|저녁|밤)(?=(?:에[도는]?|[은는이가의])?(?!\w))"),
    "session": re.compile(r"(?<![가-힣])오[전후](?=에|[은는이가의 ]|$)"),
    "relative": re.compile(r"작년|올해|전월"),
    "channel": re.compile(r"온라인|현장|사전|방문 접수|전화|이메일"),
    "charge": re.compile(r"(?<![가-힣])[가-힣]{2,8}(?:비|료)(?=[은는이가을를의 ]|$)"),
}
_FIELDS = (
    r"작사|노랫말|가사", r"작곡|편곡", r"번역|옮긴|옮겼", r"대본|극작",
    r"저자|글쓴이|집필|원작|글[을은씨귀]|문안|썼|쓴 사람", r"그린이|그린 |그렸|그림(?!책)|삽화|작화|일러스트",
    r"연출", r"주연", r"초연|(?:첫|처음) *(?:공연|연주)", r"발행|발간|간행|출간|출판|창간|처음 나|나온 날짜",
    r"기법|제작|만들 때|판화", r"해설", r"상영|영화", r"강연|강의", r"공연|음악회",
    r"신청|접수", r"관람", r"입장|들어[갈가]", r"발권|예매", r"대출", r"대관|빌릴",
    r"출발|출항|떠날", r"집결|모[입인여이]", r"마감|끝[나난내납났]|종료|폐장", r"시작",
    r"우천|비가 |비 오는|비를 만나|비로 취소|보슬비|약한 비", r"배포|배부|나[눈눠눴]", r"대여",
    r"개방|영업|문을 [열닫]|휴관|쉬[지는]", r"촬영|찍[은었]", r"기부|기증", r"이용자|방문객",
    r"관객|관람객", r"(?<![가-힣])정원|인원", r"후원", r"발송|보[냈낸]", r"참여|참가",
    r"예약", r"휴무|점심시간", r"운행|버스|셔틀", r"대회|경기", r"주민|거주지|주소|사는 곳|가입",
    r"요금|무료|유료|비용|면제|공짜", r"기념식", r"어린이|유아|학생", r"온도|기온|수온",
    r"복사|복제", r"등록|가입", r"출입구|출입문|입구", r"반입|가지고 들어", r"발급",
)
_CONCEPTS = tuple(re.compile(field) for field in _FIELDS)
_ASIDE = re.compile(
    r"받침대|액자|가장자리|보관 상자|표지|부록|홍보|예행|연습|리허설|재연|재공연|시연|"
    r"편집회의|직원 회의|설명회|발표회|기념품|장비 대여|예매 창구|준비 시간|전날|끝난 뒤|마친 뒤|"
    r"마지막 주문|무관하게|앞 식당|뒤에 열|물품 판매|공연의 관람"
)
_UNRELATED_FIELD = re.compile(r"(?<![가-힣])([가-힣]{2,16})[과와] (?:무관하게|관계없이|상관없이)")
_SLOT = re.compile(
    r"상영|강연|공연|해설|(?<![가-힣])회의|관람(?!객)|입장|신청|접수|발권|예매|출발|집결|대관|대출|발급|"
    r"작사|작곡|편곡|그림(?!책)|글쓴이|연출|무대 디자인|대본|촬영|설명회|발표회|편집"
)
_UNIT_WORD = (r"킬로그램|킬로미터|밀리리터|(?:세?제곱)?미터|리터|kg|km|ml|cm|%(?:포인트|p)?|[㎡㎥]|톤|g|m|l|건|명|개|"
              r"가구|곳|권|부|장|매|종|상자|통|그루|포기|점|등급|판|세|원")
# Require the whole unit, followed at most by a particle or a predicate.
# Unicode word characters include both Korean compounds and superscript digits.
_UNIT_END = (
    r"(?=(?:뿐|쯤|가량|정도)?(?:" + "|".join(sorted(_QUOTE_PARTICLES)) +
    r"|당|씩|마다|밖에|간|"
    r"이?(?:나|다|라(?:서|면|는데)?)|입니다|인(?:데|가요?|지)?|임을?|이(?:고|며|면|므로|지만)|"
    r"(?:이었|였)(?:다[는고]?|습니다|고|으며|나요?|으나|지만|는데|으면|으므로)|입니까|이야|예요|이에요|"
    r"(?:이상|이하|미만|초과|이내|내외)(?:[은는만]|이면)?)?(?![\w/^⁺⁻]))"
)
_AMOUNT_PREFIX = re.compile(
    r"(?<![a-z\d.,/^+−-])([+−-]?\d{1,12}(?:,\d{3}){0,2}(?:\.\d{1,8})?) *(" + _UNIT_WORD + r")", re.I
)
_AMOUNT = re.compile(_AMOUNT_PREFIX.pattern + _UNIT_END, re.I)
_UNIT_BOUNDARY = re.compile(_UNIT_END)
# A longer unit can be compared literally, without inheriting its prefix's
# conversion factor. An unparsed predicate instead leaves the comparison open.
_UNIT_EXTENSION = re.compile(r"(?:[²³]|\^[23]|/[a-z]{1,8}|(?![이인임일였라])[가-힣]{1,12}?)" + _UNIT_END, re.I)
_UNREAD_UNIT = "?"
_WH_UNIT = re.compile(r"몇 *(" + _UNIT_WORD + r")" + _UNIT_END, re.I)
_UNITS = {"장": "매", "킬로그램": "kg", "미터": "m", "킬로미터": "km", "밀리리터": "ml", "리터": "l", "%포인트": "%p"}
_SCALE = {"톤": ("g", 1_000_000), "kg": ("g", 1000), "km": ("cm", 100_000),
          "m": ("cm", 100), "l": ("ml", 1000)}
_RAW_TIME = re.compile(r"(?<!\d)(오[전후] *|밤 *|낮 *)?(\d{1,3})(?:시 *(\d{1,3})분|:(\d{2,3}))")
_AGE_LIMIT = re.compile(r"(?<!\d)(\d{1,2}) *세(?:[를을])? *(이상|초과|미만|이하|부터)")
_QUALIFIED_AMOUNT = re.compile(r"이상|미만|이내|초과|이하|내외|최[대소]|대략|가량|정도|쯤|밖에|이(?:라)?면|약 |[~∼]")
_PERMISSION = re.compile(rf"(?:{_ELIG_POS_BODY_PAT}|{_ELIG_NEG_BODY_PAT})(?=는 |고 |$)")
_PAST_ACTION = re.compile(r"(?<!\w)(?:열(?:었|렸|리?지 않았)|([가-힣]{2,12})(?:했|하지 않았))(?:다|습니다)(?=는 |고 |$)")
_DECREASE = re.compile(r"하락|감소|내려[간갔]|낮[았은다습아]|줄[어었]|떨어[졌지]|영하")
_DECREASE_LABEL = re.compile(r"(?:영하|(?:하락|감소)(?:폭|율|량|분)?[은는이가]?) *$")
_DIRECTION = re.compile(_DECREASE.pattern + r"|상승|증가|높[았은다습아]|올랐|늘[어었]|(?<!\d)[+−-]\d")
_ALTERNATE_EVENT = re.compile(r"(?<!\w)[가-힣]{2,10}(?:회|단|반|부|팀)(?=[은는이가의에을를 ]|$)")
_RAIN_WORD = re.compile(r"우천|비가 |비 오는|비를 만나|비로 취소|보슬비|약한 비")
_WRONG_CONDITION = re.compile(r"강풍|맑은 날|비가 (?:오지 않|안 오)")
_REQUESTED_NOUN = re.compile(r"(?<![가-힣])([가-힣]{2,16})[은는이가을를] ")
_OBJECT = re.compile(
    r"(?<![가-힣])([가-힣]{2,16})[을를은는] (?:다시 |재)?(발급|복사|실[을어]|반입|가지고 들어|배포|운반|대여|판매|수령|촬영)"
)
_TOTAL = re.compile(r"전체|모든|전원")
_SUBSET = re.compile(r"일부|응답자|설문에|중 (?:성인|아동|남성|여성|학생)")
_MEASURE_FIELD = {"g": re.compile(r"무게|중량"), "cm": re.compile(r"길이|거리"), "ml": re.compile(r"부피|용량")}
_VOLUME = re.compile(r"(?<!\d)(?:제?(\d{1,3}) *권|([첫두세네]) *(?:번째 *)?권)")
_ROUND = re.compile(
    r"(?<!\w)(?:(?:제 *)?(\d{1,3}) *(?:차시?|회차|번째)|제 *(\d{1,3}) *회|([첫두세네]) *번째)(?! *권)(?=[은는이가에의 ]|$)"
)
_REPETITIONS = re.compile(r"(?<!\w)(?<!제 )(\d{1,9}|[가-힣]{1,3}) *(?:차례|회)(?=[은는이가를의 ]|$)")
_ORDINAL = {"첫": "1", "두": "2", "세": "3", "네": "4"}
_NAMED_PAIR = re.compile(r"(?<!\w)((?:[가-힣]{2,16} )??[가-힣]{2,16}?)(?:에서는?|에는|[은는이가의])(?!\w)")
_CLASS_NAME = re.compile(r"(?<!\w)(?:([가-힣]{2,12}) )?([가-힣]{2,12}) (?:교실|수업|강좌|강습|교육)(?=[은는이가의에을를 ]|$)")
_FEE_SCOPE = re.compile(r"(무료|유료) ([가-힣]{2,12})")


def _words(text):
    words = set()
    text = re.sub(r"\d[가-힣]+|[월화수목금토일]요일[가-힣]*", " ", text)
    for token in _LABEL.findall(text):
        stem = _PARTICLE.sub("", token)
        if len(stem) < 2:
            stem = token
        if stem not in _NOISE and token not in _NOISE:
            words.add(stem)
    return words


def _subject_name(text, *, after_title=False):
    for pair in _NAMED_PAIR.finditer(text):
        if after_title and not pair[0].endswith(("이", "가", "에서", "에서는")):
            continue
        first = pair[1].partition(" ")[0]
        if first not in _NOISE and not _CHECK.fullmatch(first) and len(name := pair[1].replace(" ", "")) >= 4:
            return name


def _different_classes(a, b):
    left, right = _CLASS_NAME.search(a), _CLASS_NAME.search(b)
    if not left or not right or _CALENDAR.search(left[0] + " " + right[0]):
        return False
    return left[2] != right[2] or bool(left[1] and right[1] and _PARTICLE.sub("", left[1]) != _PARTICLE.sub("", right[1]))


def _dimensions(text, requested=None):
    """For each candidate, inspect only requested scopes and calendar labels."""
    dates = _CALENDAR.findall(text)
    result = {end: {d.lstrip("0") for d in dates if d.endswith(end)} for end in ("년", "월", "요일")}
    if requested is None or requested["월일"]:
        result["월일"] = {f"{int(m)}월{int(d)}일" for p in (_MONTH_DAY, _SHORT_DATE) for m, d in p.findall(text)}
    if requested is None or requested["institution"]:
        result["institution"] = {name.replace(" ", "") for name in _INSTITUTION.findall(text)}
    result["holiday"] = {d for d in dates if d in {"평일", "주말", "휴일", "공휴일"}}
    text = (text.replace("우리말", "한국어").replace("첫 판", "초판").replace("지난해", "작년")
            .replace("전년", "작년").replace("전달", "전월").replace("전자우편", "이메일")
            .replace("관람객", "관객").replace("출연진", "출연자").replace("인터넷", "온라인"))
    need_period = requested is None or requested["period"] or requested["session"]
    without_clock = _CLOCK.sub("", text) if need_period else text
    result.update((key, set(pattern.findall(without_clock if key in {"period", "session"} else text)))
                  for key, pattern in _SCOPE.items() if requested is None or requested[key])
    if "period" in result:
        result["period"] = {"주간" if x in {"주간", "낮"} else "야간" for x in result["period"]}
    if "status" in result:
        result["status"] = {"최종" if x in {"최종", "확정"} else "잠정" for x in result["status"]}
    for key, pattern in (("volume", _VOLUME), ("round", _ROUND)):
        if requested is None or requested[key]:
            result[key] = {str(int(v)) if v.isdigit() else _ORDINAL[v] for pair in pattern.findall(text) for v in pair if v}
    return result


def _slots(text):
    normalized = text.replace("접수", "신청").replace("예매", "발권")
    normalized = re.sub(r"삽화|작화|그린 ?이|그렸|일러스트", "그림", normalized)
    normalized = re.sub(r"집필|글씨|글귀|문안|(?<![가-힣])글[을은는]|문구(?:[은는]|[을를] [가-힣]{2,6}[이가] )", "글쓴이", normalized)
    return set(_SLOT.findall(normalized))


def _spoken_unit(unit):
    if unit in {"㎡", "㎥", "제곱미터", "세제곱미터"}:
        from ._korean_year_table import _measure
        return _measure(unit)[1]
    return _UNITS.get(unit, unit)


def _amounts(text, *, compounds=False):
    amounts = {}
    for match in (_AMOUNT_PREFIX if compounds else _AMOUNT).finditer(text):
        unit = match[2].lower()
        if compounds and not _UNIT_BOUNDARY.match(text, match.end()):
            if not (tail := _UNIT_EXTENSION.match(text, match.end())):
                amounts[_UNREAD_UNIT] = set()
                continue
            unit += tail[0].replace("^2", "²").replace("^3", "³")
        unit = _spoken_unit(unit)
        kind, scale = _SCALE.get(unit, (unit, 1))
        value = Decimal(match[1].replace(",", "").replace("−", "-")) * scale
        if (match[1][0] not in "+−-" and (_DECREASE.search(text, match.end(), match.end() + 12)
                or _DECREASE_LABEL.search(text, max(0, match.start() - 10), match.start()))):
            value = -value
        amounts.setdefault(kind, set()).add(value)
    for unit in _WH_UNIT.findall(text):
        unit = _spoken_unit(unit.lower())
        amounts.setdefault(_SCALE.get(unit, (unit, 1))[0], set())
    # 제3회 and 3회차 identify a session. Bare 3회 and 세 차례 count occurrences.
    if "회" in text or "차례" in text:
        for item in _REPETITIONS.findall(text):
            number = int(item) if item.isdigit() else _HOURS.get(item)
            if number is not None:
                amounts.setdefault("회", set()).add(Decimal(number))
    if not amounts:
        for kind, pattern in _MEASURE_FIELD.items():
            if pattern.search(text):
                amounts[kind] = set()
    return amounts


def _only_request(query):
    """A refutation request may itself quote a positive proposition."""
    if re.search(r"반박(?:하지| 말고|할 필요|이 아니라)|지지하지|여부|모른다면|맞든|달라도", query):
        return None
    if _AGAINST.search(_SUBJECT.sub(" ", query)):
        return "refute"
    if _CHECK.search(query):
        # A statement that the result is unknown can itself be the claim.
        if not _state(query, request=True) or _CHECK.search(re.sub("미정|미상", "", query)):
            return None
    if _ONLY.search(_FORMAT_ONLY.sub("", query)):
        return "support"
    if re.search(r"\d", query) and (claim := event_quote_claim(query)):
        # Distinguish a request for a literal passage from a general
        # statistical claim, which has separate scope and unit checks.
        if (_MONTH_DAY.search(claim) or _CLOCK.search(claim)
                or _AMOUNT.search(claim) and re.search(r"구절|문장|문구|출처|대목|원문", query.partition(claim)[2])):
            return "support"
    return None


def _date_answer(text):
    """A proposed deadline can change. A date naming a session or count remains a filter."""
    day, action = _MONTH_DAY.search(text), _DATE_FIELD.search(text)
    if not day or not action or _CLOCK.search(text) or _AMOUNT.search(text) or re.search(r"몇|시각|시간", text):
        return False
    return day.start() > action.start() or day.start() > 0 and text[day.end():].startswith("에 " + action[0])


def _age_relation(request, statement, ages, observed, claim):
    """An age identifies an audience. Compare the action and polarity within that audience."""
    rule = _PERMISSION.search(statement)
    if (len(ages) != 1 or len(observed) != 1 or not rule or rule.end() != len(statement)
            or _AGE_LIMIT.search(request) or _ELIG_CLAUSE_COND.search(request[:claim.end()] + " " + statement)
            or STATEMENTS.search(statement) or NEGATED.search(statement[:rule.start()])):
        return "uncertain"
    action, allowed = _eligibility_polarity(claim[0])
    other, permitted = _eligibility_polarity(rule[0])
    if action != other:
        return "unrelated"
    if limit := _AGE_LIMIT.search(statement):
        value, = ages
        number = int(limit[1])
        applies = {"이상": value >= number, "부터": value >= number, "초과": value > number,
                   "미만": value < number, "이하": value <= number}[limit[2]]
        if not applies:
            # A ban outside this age group does not establish permission.
            if not permitted:
                return "uncertain"
            permitted = False
    elif ages != observed:
        return "unrelated"
    elif re.search(r"[가-힣]{2}만 ", statement[:rule.start()]):
        return "uncertain"
    return "same" if allowed == permitted else "different"


def _state(text, *, request=False):
    """Read a state only when it is the asserted predicate, not a word in the subject."""
    if request and (report := _ASSERTION.search(text) or _REPORT.fullmatch(text)):
        text = report[1]
    if state := _STATE.search(text):
        topics = _STATE_TOPIC.findall(text, 0, state.start())
        topic = next((t for t in reversed(topics) if not _CALENDAR.fullmatch(t.removesuffix("에"))), None)
        if state[3]:
            return state[3], state[4] == "없", topic
        name, denied = state[1], bool(state[2])
        if name in {"확정", "집계"}:
            if request and not denied and (_AMOUNT.search(text) or _CLOCK.search(text)):
                return None  # A confirmed count/time is still a numerical claim.
            return "미" + name, not denied, topic
        return "미확정" if name == "확정 전" else name, denied, topic


def _value_conflict(request, statement, amounts=None):
    """Compare explicitly supplied values only after their subjects have been selected."""
    wanted, actual = amounts or (_amounts(request, compounds=True), _amounts(statement, compounds=True))
    if proposed := _state(request, request=True):
        if STATEMENTS.search(statement):
            return "uncertain"
        if any(wanted.values()) and wanted != actual:
            return "unknown"
        if clocks := _CLOCK.findall(request):
            times = _CLOCK.findall(statement)
            if len(clocks) != 1 or len(times) != 1 or _minutes(clocks[0]).isdisjoint(_minutes(times[0])):
                return "unknown"
        if observed := _state(statement):
            name, denied, topic = proposed
            other, negative, subject = observed
            if name != other or (topic and subject and not (topic.endswith(subject) or subject.endswith(topic))):
                return "unrelated"
            return "same" if denied == negative else "different"
        return "unknown" if _UNSET.search(statement) else "uncertain"
    if _UNSET.search(statement):
        # A following note may be about a different field. Never discard an
        # explicit number because another named count has not been collected.
        parts = STATEMENTS.split(statement, maxsplit=1)
        if len(parts) == 2 and not _UNSET.search(parts[0]):
            topic = re.search(r"(?<![가-힣])([가-힣]{2,16})(?: 수)?[은는이가] ", parts[1])
            if not topic or topic[1] not in request and topic[1] not in parts[0]:
                return "uncertain"
        return "unknown"
    if (verdict := _REPORTED.search(request)) and NEGATED.search(verdict[1]):
        return "uncertain"
    if wanted and (_UNREAD_UNIT in wanted or _UNREAD_UNIT in actual):
        return "uncertain"
    if wanted.keys() == actual.keys() == {"세"} and (claim := _PERMISSION.search(request)):
        return _age_relation(request, statement, wanted["세"], actual["세"], claim)
    if (wanted == actual and (any(wanted.values()) or _WEEKDAY.search(request)) and not STATEMENTS.search(statement)
            and (claim := _PAST_ACTION.search(request)) and (seen := _PAST_ACTION.search(statement))
            and claim[1] == seen[1] and seen.end() == len(statement)
            and _CALENDAR.findall(request) == _CALENDAR.findall(statement)
            and not (_CLOCK.search(request) or _CHANGE.search(statement))):
        if (sum(map(len, wanted.values())) > 1 or wanted and _QUALIFIED_AMOUNT.search(request + " " + statement)
                or NEGATED.search(statement[:seen.start()])
                or _ELIG_CLAUSE_COND.search(statement[:seen.start()])):
            return "uncertain"
        return "same" if ("않" in claim[0]) == ("않" in seen[0]) else "different"
    denied = bool(_NEGATIVE_END.search(statement))

    def compare(equal):
        if equal:
            return "different" if denied else "same"
        return "uncertain" if denied else "different"

    if report := _REPORTED.search(statement):
        # The number may merely be a proposition under discussion. Do not
        # decide a double negation or an unclear verdict by numerical identity.
        if NEGATED.search(statement[:report.start()]) or not (
                _NEGATIVE_END.fullmatch(report[1]) or _VERIFIED_END.fullmatch(report[1])
                or report[1] in {"사실이 아니다", "사실이 아닙니다"}):
            return "uncertain"
    if (_CHANGE.search(statement) or re.search(r"다만|단[,，]|대신|제외|불가", statement)
            or not denied and re.search(r"아니|아닌|않", statement)
            or re.search(r"아니|아닌|않|불가|제외|금지", request)):
        return None
    asked, seen = _CLOCK.findall(request), _CLOCK.findall(statement)
    if proposed := _YEAR_ANSWER.fullmatch(request):
        year = _YEAR_ANSWER.fullmatch(statement)
        return compare(proposed[2] == year[2]) if year and proposed[1] == year[1] else "uncertain"
    date_value = _date_answer(request)
    if (asked or date_value) and (("마감" in request and "시작" in statement)
                                  or ("시작" in request and "마감" in statement)):
        return "uncertain"
    if len(asked) == 1 and seen and not _AMOUNT.search(request):
        return "uncertain" if len(seen) > 1 else compare(not _minutes(asked[0]).isdisjoint(_minutes(seen[0])))
    if date_value:
        dates, recorded = _MONTH_DAY.findall(request), _MONTH_DAY.findall(statement)
        if len(recorded) > 1:
            return "uncertain"
        if len(dates) == len(recorded) == 1:
            return compare(tuple(map(int, dates[0])) == tuple(map(int, recorded[0])))
    if len(wanted) != 1 or not wanted.keys() <= actual.keys():
        return None
    unit, = wanted
    if len(wanted[unit]) == 1 and len(actual[unit]) > 1:
        return "uncertain"
    if len(wanted[unit]) != 1 or len(actual[unit]) != 1:
        return None
    if bool(_DIRECTION.search(request)) != bool(_DIRECTION.search(statement)):
        return "uncertain"
    if _QUALIFIED_AMOUNT.search(request + " " + statement):
        return "uncertain"
    return compare(wanted[unit] == actual[unit])


def _quantity_correction(wanted, text):
    """A single explicit old/new pair with the unit requested by an open question."""
    if wanted.title or wanted.direction or not (ask := _WH_UNIT.search(wanted.text)):
        return False
    values = list(_AMOUNT.finditer(text))
    if len(values) != 2:
        return False
    old, new = values
    return (old[2] == new[2] == ask[1] and old[1] != new[1]
            and text[old.end():new.start()].strip() in {"이 아닌", "가 아닌", "이 아니라", "가 아니라"})


def _prose_rows(body, sentences=None, expired=None):
    """Preserve the full scope of a qualification and the original source offsets."""
    rows, extended = [], []
    for _, row in _checked(_sentences(body) if sentences is None else sentences, expired):
        if row.text.startswith("#"):
            continue
        if row.link and rows:
            if not extended or extended[-1] != len(rows) - 1:
                extended.append(len(rows) - 1)
            previous = rows[-1]
            # Keep qualifications in the quote, but compare the actual revision.
            # A later independent correction can still supersede that revision.
            update, end = previous.update, previous.update_end
            if update and _EXCEPTION.match(row.text.lstrip("- *_")):
                end = end or previous.end
            elif row.link == "update":
                update, end = row.start, None
            rows[-1] = previous._replace(end=row.end, update=update, update_end=end)
        else:
            rows.append(row)
    # Normalize each run once. Preserve the true end of even an oversized
    # qualification so that a short prefix cannot become a complete quote.
    for _, idx in _checked(extended, expired):
        row = rows[idx]
        rows[idx] = row._replace(text=_norm(body[row.start:min(row.end, row.start + 2000)]).rstrip(".。!"))
    return rows


class _Reading(NamedTuple):
    text: str
    direction: str | None
    title: str | None
    words: set[str]
    nouns: set[str]
    fields: set[re.Pattern]
    slots: set[str]
    activities: set[str]
    dimensions: dict[str, set[str]]
    units: dict[str, set]
    date_value: bool
    subject: str | None


class _Match(NamedTuple):
    score: int
    position: int
    mismatch: bool
    malformed: bool
    local_match: bool
    scope_gap: str | None
    from_heading: bool
    relation: str | None


def _reading(plan):
    query = _norm(plan.raw_query)
    if not _READING.search(query) or re.search(r"각각|둘 다|(?:서로|끼리) 비교|차이점|검색어|제외하고", query):
        return None
    claim = _ASSERTION.search(query)
    if claim and _ASSERTION.search(query, claim.end()):
        return None
    request = claim[1] if claim else _norm(plan.raw_query.strip().splitlines()[-1])
    titles = _SUBJECT.findall(request)
    if len(titles) > 1 or titles and _WORK_DELIMITERS.get(titles[0][0]) != titles[0][2]:
        return None
    title = titles[0][1].replace(" ", "") if titles else None
    question = _SUBJECT.sub(" ", request)
    words = _words(question)
    nouns = set(_REQUESTED_NOUN.findall(question)) & words
    leading = re.match(r"([가-힣]{2,16}) [가-힣]{2,16}", question)
    if leading and not title and leading[1] in words:
        nouns.add(leading[1])
    dimensions = _dimensions(question)
    if plan.comparison_requested and len(dimensions["년"]) > 1:
        return None
    fields = {p for p in _CONCEPTS if p.search(question)}
    slots = _slots(question)
    activities = set(_ALTERNATE_EVENT.findall(question))
    units = _amounts(question, compounds=True)
    # A source name or status alone supplies no local predicate.
    conditions = any(values for kind, values in dimensions.items() if kind not in {"institution", "status"})
    if not title and (len(words) < 2 or not (
            fields or conditions or units or slots & {"그림", "글쓴이"} or _CLOCK.search(question)
            or _OBJECT.search(question) or _state(question, request=True))):
        return None
    # Publication years and event dates may themselves be disputed.
    if title:
        for kind in ("년", "월", "월일", "요일", "holiday", "institution"):
            dimensions[kind].clear()
        units = {}
    else:
        dimensions["volume"].clear()
        if (re.search(r"열[리린]|요일[은이가]|요일에만 있|상영일|기념식|첫 (?:회|행사)", question)
                and not _CLOCK.search(question)):
            dimensions["요일"].clear()
    if not (_CLOCK.search(question) or "마감" in question or "현장에서" in question
            or re.search(r"(?:온라인|현장|사전|방문|전화) *(?:접수|신청|예약|예매|발권)", question)):
        dimensions["channel"].clear()
    date_value = not title and len(dimensions["월일"]) == 1 and _date_answer(question)
    if len(dimensions["년"]) == 1 and _YEAR_ANSWER.fullmatch(question):
        dimensions["년"].clear()
    if date_value or len(dimensions["월"]) == 1 and not dimensions["월일"] and re.search("마감일|발행|예약", question):
        dimensions["월"].clear()
        dimensions["월일"].clear()
    # A role following the title can be what the question asks for.
    role = title and request.startswith(titles[0][0]) and re.search(r"누구|누가", question)
    subject = (_subject_name(question, after_title=bool(role))
               if (units or title) and not dimensions["institution"] else None)
    return _Reading(question, _only_request(query), title, words, nouns, fields, slots,
                    activities, dimensions, units, date_value, subject)


def _match_statement(wanted, idx, row):
    """Use roles and conditions as discriminators, not the proposed figure."""
    if len(row.text) > 2000 or row.text.endswith(("?", "？")):
        return None
    if wanted.title and not any(t.replace(" ", "") == wanted.title and _WORK_DELIMITERS.get(a) == b
                                for a, t, b in _SUBJECT.findall(row.text)):
        return None
    request = wanted.text
    text = _SUBJECT.sub(" ", row.text)
    common = wanted.words & _words(text)
    subject = _subject_name(text) if wanted.subject else None
    if subject and wanted.subject == subject:
        common.add(subject)
    named = wanted.dimensions["institution"]
    if not wanted.title and not common and not (named and wanted.units and _AMOUNT.search(text)):
        return None
    observed = _dimensions(text, wanted.dimensions)
    local = {p for p in wanted.fields if p.search(text)}
    quantities = _amounts(text, compounds=True)
    unit_match = bool(wanted.units.keys() & quantities.keys())
    from_heading = False
    # A heading can supply only a missing label for a local value.
    if row.heading and (len(common) >= 2 or unit_match or local or _CLOCK.search(text)):
        fallback = [k for k in (*_NAMED_SCOPE, "년", "월") if wanted.dimensions[k] and not observed[k]]
        if fallback:
            heading = _dimensions(row.heading, wanted.dimensions)
            for kind in fallback:
                observed[kind] = heading[kind]
                from_heading |= bool(heading[kind])
    if wanted.dimensions["session"] and not observed["session"]:
        # A 24-hour clock is unambiguous. Bare 1–12 cannot distinguish
        # morning and afternoon without a label.
        clocks = _CLOCK.findall(text)
        if len(clocks) == 1 and len(minutes := _minutes(clocks[0])) == 1:
            observed["session"] = {"오전" if min(minutes) < 720 else "오후"}
    if not wanted.title and not common and not (unit_match and named & observed["institution"]):
        return None
    scope_gap = None
    if (any(wanted.dimensions[k] and not observed[k] for k in _NAMED_SCOPE)
            or wanted.date_value and not (_MONTH_DAY.search(text)
                or _DATE_FIELD.search(text) or _UNSET.search(text) or _NEGATED_EVENT.search(text))):
        scope_gap = "missing"
    elif any(wanted.dimensions[k] and wanted.dimensions[k].isdisjoint(observed[k]) for k in _NAMED_SCOPE):
        scope_gap = "different"
    shared = sum(len(v & observed[k]) for k, v in wanted.dimensions.items() if v)
    conflict = any(v and observed[k] and v.isdisjoint(observed[k]) for k, v in wanted.dimensions.items())
    # A source may put a verb between a name and a role. Keep the match
    # when both are present along with the requested scope and measure.
    if (subject and wanted.subject != subject and wanted.subject[-2:] == subject[-2:]
            and not (shared and unit_match and any(
                wanted.subject.startswith(v) and wanted.subject[len(v):] in common for v in common))):
        conflict = True
        scope_gap = "different"
    months = wanted.dimensions["월"]
    if len(months) > 1 and observed["월"] and not months.issubset(observed["월"]):
        conflict = True
    activities, events = wanted.activities, set(_ALTERNATE_EVENT.findall(text))
    if subject and subject == wanted.subject:
        # A troupe or team is not a second match for the event it attended.
        activities = {v for v in activities if not subject.endswith(v)}
        events = {v for v in events if not subject.endswith(v)}
    same_kind = any(a[-1] == b[-1] for a in activities for b in events)
    if not wanted.title and len(common) < 2 and not (
            shared or unit_match or same_kind or local and conflict and any(len(w) >= 3 for w in common)
            or scope_gap == "different" and named and _CLOCK.search(request)
            and (_UNAVAILABLE.search(text) or _NEGATED_EVENT.search(text))):
        return None
    if same_kind and activities.isdisjoint(events):
        conflict = True
        if subject and subject == wanted.subject:
            scope_gap = "different"
    if (wanted.units and quantities and not unit_match
            and _UNREAD_UNIT not in wanted.units and _UNREAD_UNIT not in quantities):
        conflict = True
    if (unit_match and (detached := _UNRELATED_FIELD.search(text)) and detached[1] in wanted.words
            and not _UNRELATED_FIELD.search(request)):
        conflict = True
    ancillary = bool(_ASIDE.search(text) and not _ASIDE.search(request))
    slots = _slots(text)
    if wanted.slots and slots and wanted.slots.isdisjoint(slots):
        conflict = True
    roles = {"그림", "글쓴이"}
    creator = creator_relation(request, text) if wanted.slots & roles and wanted.direction == "support" else None
    if creator == "different" or wanted.slots & roles and slots & roles and not (wanted.slots & slots & roles):
        conflict = True
    if (wanted.direction == "support" and not row.update and not STATEMENTS.search(text)
            and (_CLOCK.search(request) or _MONTH_DAY.search(request) or _WEEKDAY.search(request))
            and (_NEGATED_EVENT.search(text) or _UNAVAILABLE.search(text) and not _UNSET.search(text))
            and not (_CHANGE.search(request) or NEGATED.search(request) or _REPORTED.search(text)
                     or _state(request, request=True))):
        conflict = True
    if wanted.direction == "support" and _WITHDRAWN.search(text):
        conflict = True
    if "신청" in wanted.slots and "신청" not in slots and ("현장" in request or "세" in wanted.units):
        conflict = True
    if ("과정" in request and re.search(r"들을|수강|참여", request)
            and "관람" in slots and not re.search(r"수강|참여|과정", text)):
        conflict = True
    if re.search(r"초연|첫 공연", request) and re.search(r"낭독회|연습|발표회|기념공연", text) and "초연" not in text:
        conflict = True
    # Do not borrow an age or price from a similarly named activity.
    if ((wanted.dimensions["cohort"] or "세" in wanted.units or _DATE_FIELD.search(request))
            and _different_classes(request, text)):
        conflict = True
    if ((fee := _FEE_SCOPE.search(request)) and (other_fee := _FEE_SCOPE.search(text))
            and fee[1] != other_fee[1] and other_fee[2].startswith(fee[2])):
        conflict = True
    rain = bool(_RAIN_WORD.search(request))
    if rain and _WRONG_CONDITION.search(text):
        conflict = True
    if wanted.units and (when := _CLOCK.search(request.replace("새벽", "오전"))) and (actual := _CLOCK.search(text)):
        if _minutes(when[0]).isdisjoint(_minutes(actual[0])):
            conflict = True
    if ancillary and (wanted.title or re.search("전날|기념품|장비 대여|앞 식당|공연의 관람|마지막 주문", text)):
        conflict = True
    subset = bool(_SUBSET.search(text) and not _SUBSET.search(request) and "%" in text)
    if subset and _TOTAL.search(request) and not _TOTAL.search(text):
        conflict = True
    if re.search(r"(?:기념식|개막식|시상식|행사)의? (?:요일|날짜)", request) and not local and observed["요일"]:
        conflict = True
    if (obj := _OBJECT.search(request)) and obj[1] not in text:
        if (other := _OBJECT.search(text)) and obj[2] == other[2]:
            conflict = True
    time_question = _CLOCK.search(request) or re.search(r"몇 *시|시각|시간|언제|마감", request)
    malformed = bool(time_question and any(
        int(m[2]) > (12 if m[1] else 23) or int(m[3] or m[4]) > 59 for m in _RAW_TIME.finditer(text)
    ))
    # Bridge a lexical gap only for a co-scoped field and a named subject.
    physical = bool(wanted.units.keys() & quantities.keys() & _MEASURE_FIELD.keys())
    status = wanted.dimensions["status"] and wanted.dimensions["status"] & observed["status"]
    # An escaped label can introduce a real denial. The predicate must
    # occur outside the label and all other markup remains protected.
    start = 0
    if (wanted.direction == "refute" and (lead := _ESCAPED_LEAD.match(row.text))
            and any(p.search(row.text, lead.end()) for p in local)):
        start = lead.end()
    mismatch = conflict or malformed or row.protected or bool(_MARKUP.search(row.text, start))
    relation = (_value_conflict(request, row.text, (wanted.units, quantities))
                if (wanted.direction or unit_match and any(wanted.units.values())) and not (mismatch or scope_gap or row.update)
                and row.end - row.start <= 2000 and (not wanted.title or _UNSET.search(row.text)) else None)
    mismatch |= relation == "unrelated"
    linked = bool(len(common) >= 2 and (creator == "same" or rain and _RAIN_WORD.search(text)
                  or (wanted.dimensions["년"] & observed["년"] or physical or status) and unit_match
                  and relation == "same"))
    score = (3 * len(common) + 6 * len(wanted.nouns & common) + 4 * len(local) + 9 * shared
             + 4 * bool(_UNSET.search(text) or _CHANGE.search(text)) + 4 * physical - 8 * (ancillary or subset))
    return _Match(score, idx, mismatch, malformed, linked, scope_gap, from_heading, relation)


def _record_lookup(wanted, body, rows, answer):
    """Let the record reader keep the full named field ahead of a less specific lead."""
    if wanted.direction or "- **" not in body or _CHANGE.search(wanted.text) or _CHANGE.search(answer.text):
        return False
    # An independent denial still answers the question. A qualification
    # about only some objects must not displace the named field on its own.
    lead = STATEMENTS.split(answer.text, maxsplit=1)[0]
    if NEGATED.search(lead) or _UNSET.search(lead):
        return False
    for row in rows:
        title = re.fullmatch(r"\*\*([가-힣]+(?: [가-힣]+)+)\*\*", row.text)
        if not title or title[1] not in wanted.text:
            continue
        subject = re.match(rf"(?:(?:기록|목록|자료)에서 )?(?:(?:이|그|해당) )?{re.escape(title[1])}의? ",
                           wanted.text)
        if not subject or not (fields := _FIELD_LIST.match(body, row.end)):
            continue
        request = wanted.text[subject.end():]
        for label in re.findall(r"(?m)^- \*\*([^*]+)\*\* ", fields[0]):
            key = _norm(label)
            if request.startswith(key) and key not in answer.text and _FIELD_REQUEST.match(request, len(key)):
                return True
    return False


def _labelled_notice(query, body, rows, candidates, maximum):
    """Keep parallel weekday labels only for a uniquely stated quotation target."""
    if "요일" not in query or not (claim := event_quote_claim(query)):
        return None
    requested = _notices(claim, request=True)
    if len(requested) != 1:
        return None
    target, = requested
    if not target.day or target.field not in {"주제", "개최 장소", "집결 장소"}:
        return None
    answer = None
    days = set()
    labels = []
    for hit in candidates:
        row = rows[hit.position]
        notices = _notices(row.text)
        if (row.protected or len(notices) != 1 or _UNSET.search(row.text) or _CHANGE.search(row.text)
                or re.search(r"(?:준비|조율|선정|섭외) 중", row.text)):
            return None
        item, = notices
        if item.event != target.event or item.field != target.field or item.group != target.group:
            continue
        # A repeated day may indicate a revision. Do not choose one of
        # two values for the same slot on its wording alone.
        if not item.day or item.day in days:
            return None
        days.add(item.day)
        labels.append(row)
        if item == target and not hit.mismatch:
            answer = hit.position
    if answer is None:
        return None
    row = rows[answer]
    if (len(labels) == len(candidates) and labels[-1].end - labels[0].start <= maximum
            and all(not body[a.end:b.start].strip(" \t") for a, b in pairwise(labels))):
        return Passage(labels[0].start, labels[-1].end, ranked=True)
    return Passage(row.start, row.end, ranked=True)


class _Scan:
    """Reuse the same request's source analysis for document, section and preview."""

    def __init__(self):
        self.rows = self.matches = None
        self.notices = {}

    def sentences(self, body, expired):
        if self.rows is None:
            self.rows = list(_sentences(body, expired))
        return self.rows

    def candidates(self, body, wanted, expired):
        if self.matches is None:
            rows = _prose_rows(body, self.sentences(body, expired), expired)
            matches, seen = [], {}
            pipe_table = False
            if "|" in body:
                from ._section_notes import _DIVIDER
                pipe_table = _DIVIDER.search(body)
            for idx, row in _checked(rows, expired):
                if pipe_table and "|" in row.text:
                    continue
                # Repeated notices still occupy independent positions and may
                # prevent a unique choice. Their lexical analysis is identical.
                key = row.text, row.heading, row.protected, bool(row.update)
                if key not in seen:
                    seen[key] = _match_statement(wanted, idx, row)
                if hit := seen[key]:
                    matches.append(hit._replace(position=idx))
            self.matches = rows, matches
        return self.matches


def visible_work_passage(body, prose, target, expired, *, author=False):
    """Keep a sole visible attribution separate from a hidden namesake."""
    try:
        match = None
        for row in _prose_rows(prose, expired=expired):
            if (author and match and not _WORK_MARK.search(row.text) and _CREDIT_REFERENCE.search(row.text)
                    and not body[match.end:row.start].strip()):
                return None  # A following credit may qualify the same work.
            if row.protected or not any(_WORK_DELIMITERS.get(mark[1]) == mark[3] and mark[2].replace(" ", "") == target
                                        for mark in _CREDIT_TITLE.finditer(row.text)):
                continue
            if author and not literary_attribution(row.text):
                if _CREDIT_REFERENCE.search(row.text):
                    return None
                continue
            if match or prose[row.start:row.end] != body[row.start:row.end]:
                return None
            if author and (row.update or _EARLIER.search(row.text) or STATEMENTS.search(row.text)
                           or not _NUMERIC_TILDE.search(row.text)):
                return None
            match = Passage(row.start, row.end, unbound=author or bool(row.update), ranked=True, scoped=True)
        return None if expired and expired() else match
    except _Expired:
        return None


def _title_revision(wanted, body, rows, idx, maximum):
    """A title assigned to a named subject can change. A title naming the subject cannot."""
    def assigned(text):
        mark = _SUBJECT.search(text)
        if (mark and _WORK_DELIMITERS.get(mark[1]) == mark[3] and not _SUBJECT.search(text, mark.end())
                and _REQUESTED_NOUN.search(text, 0, mark.start())
                and not re.match(r"(?:의|에서|[은는이가]) ", text[mark.end():])):
            return mark

    row = rows[idx]
    title = assigned(row.text)
    if not title or len(anchor := _words(row.text[:title.start()]) & wanted.words) < 2:
        return None
    previous = _SUBJECT.sub(" ", row.text)
    for other in rows[max(0, idx - 1):idx + 2]:
        if other is row or other.protected or not (new := assigned(other.text)):
            continue
        first, last = sorted((row, other))
        if body[first.end:last.start].strip() or new[2].replace(" ", "") == wanted.title:
            continue
        current = _SUBJECT.sub(" ", other.text)
        if anchor <= _words(current) and _connection(previous, current, None, False) == "update":
            if last.end - first.start > maximum >= other.end - other.start:
                first = last = other
            return Passage(first.start, last.end, unbound=True, ranked=True, scoped=True)


def _contrast(plan, body, maximum, scan, expired):
    """Rank co-occurring subject and field ahead of an identical proposed answer."""
    wanted = _reading(plan)
    if not wanted or _STRUCTURED.search(body):
        return None
    rows, candidates = scan.candidates(body, wanted, expired)
    if not candidates:
        return None
    possible = sorted((c for c in candidates if not c.mismatch and not c.scope_gap), reverse=True)
    if len(possible) > 1 and not _EARLIER.search(wanted.text):
        possible = [c for c in possible if rows[c.position].update or not _EARLIER.search(rows[c.position].text)] or possible
    # In a formatted notice the name and the requested field can occupy
    # different lines. Preserve the complete record if no self-contained
    # answer was found. An explicit claim still needs its value checked.
    if not wanted.direction and "|" in body and not any(wanted.units.values()) and (
            not possible or wanted.units and not _AMOUNT.search(rows[possible[0].position].text)
            and any(c.scope_gap == "missing" for c in candidates)):
        return None
    if not possible:
        # A rival may be useful context. It cannot establish this claim.
        top = max(candidates)
        row = rows[top.position]
        return Passage(row.start, row.end, unbound=True,
                       withhold=bool(wanted.direction and top.scope_gap != "missing") or top.malformed)
    if len(candidates) > 1 and wanted.direction != "refute":
        if notice := _labelled_notice(_norm(plan.raw_query), body, rows, candidates, maximum):
            return notice
    top = possible[0]
    row = rows[top.position]
    # Both subjects may be named in a different part of the document than
    # the requested date or session. Keep the wider context as a lead.
    if len(candidates) > 1:
        for a, b in _JOINT.findall(wanted.text):
            if (a != b and (a not in row.text or b not in row.text)
                    and any(a in r.text and b in r.text and not r.protected for _, r in _checked(rows, expired))):
                return Passage(row.start, row.end, unbound=True)
    # Keep the subject-based ranking even if a competitor repeats the
    # proposed figure. A disagreement limits support, never changes topics.
    disputed = (len(possible) > 1 and wanted.direction == "support"
                and (wanted.date_value or _CLOCK.search(wanted.text) or any(wanted.units.values()))
                and any(hit.relation in {"different", "uncertain"} for hit in possible))
    fallback = Passage(row.start, row.end, unbound=True) if disputed else None
    scoped = any(c.scope_gap for c in candidates) or bool(wanted.date_value and _MONTH_DAY.search(rows[top.position].text))
    if (not wanted.title and not any(wanted.dimensions[k] for k in _NAMED_SCOPE)
            and any(rows[c.position].protected and c.score >= top.score for c in candidates)):
        # A discarded example can be the only place naming the requested
        # object. Its existence does not make an ordinary neighbour a match.
        row = rows[top.position]
        return Passage(row.start, row.end, unbound=True, withhold=bool(wanted.direction))
    if len(possible) == 2 and wanted.units and any(wanted.dimensions[k] for k in _NAMED_SCOPE):
        earlier, later = sorted((rows[c.position] for c in possible), key=lambda r: r.start)
        a, b = _amounts(earlier.text, compounds=True), _amounts(later.text, compounds=True)
        if (not body[earlier.end:later.start].strip()
                and any(a.get(k) and b.get(k) and a[k] != b[k] for k in wanted.units)):
            return Passage(earlier.start, later.end, unbound=True, ranked=True, scoped=True)
    if len(possible) > 1 and top.score - possible[1].score < 2:
        return fallback
    if _record_lookup(wanted, body, rows, row):
        return None
    if len(possible) == 1 and wanted.title and not wanted.direction and (limit := missing_credit(wanted.text, row, body)):
        kind, title = limit
        return Passage(row.start, row.end, unbound=bool(title), implicit_subject=bool(title),
                       title=title, ranked=True, local_match=kind)
    start = row.heading_start if top.from_heading and row.heading_start is not None else row.start
    dependent = top.from_heading and row.heading_start is None
    denied_heading = row.heading_start is not None and _FORWARD_DENIAL.match(row.heading)
    if not row.update and (denied_heading or _FORWARD_DENIAL.match(row.text)):
        start = row.heading_start if denied_heading else start
        return Passage(start, row.end, unbound=True, ranked=True, scoped=True, withhold=wanted.direction == "support")
    if (not row.update and wanted.dimensions["status"] == {"최종"} and _UNSET.search(row.text)
            and not _state(wanted.text, request=True)):
        return Passage(start, row.end, unbound=True, ranked=True, withhold=bool(wanted.direction))
    if not row.update and _EARLIER.search(row.text) and not _EARLIER.search(wanted.text):
        if wanted.title and wanted.direction != "support":
            if replacement := _title_revision(wanted, body, rows, top.position, maximum):
                return replacement
        return Passage(start, row.end, unbound=True, ranked=True, withhold=wanted.direction == "support")
    if row.update and (row.update_end or row.end) - row.update <= 2000:
        current = _norm(body[row.update:row.update_end or row.end]).rstrip(".。!")
        if _EXCEPTION.match(current) and not _EARLIER.search(row.text):
            return Passage(start, row.end, unbound=True, ranked=True, scoped=True)
        independent = not wanted.title and _REVISION.search(current) and len(wanted.words & _words(current)) >= 3
        if wanted.direction == "support" and not _EARLIER.search(wanted.text):
            old_date = (_MONTH_DAY.search(wanted.text) and _MONTH_DAY.search(current)
                        and _dimensions(wanted.text)["월일"].isdisjoint(_dimensions(current)["월일"]))
            relation = _value_conflict(wanted.text, REVISION_LEAD.sub("", current))
            obsolete = _EARLIER.search(row.text) and relation == "different"
            denied = _NEGATED_EVENT.search(current) or _WITHDRAWN.search(current) or re.search(
                r"(?:사실이 (?:아니다|아닙니다)|(?:거짓|허위|사실무근)(?:이?다|입니다))$", current)
            cancelled = (_UNAVAILABLE.search(current) and not _UNSET.search(current)
                         and (_CLOCK.search(wanted.text) or _MONTH_DAY.search(wanted.text) or _WEEKDAY.search(wanted.text)))
            if (old_date or obsolete or (denied or cancelled) and not (
                    NEGATED.search(wanted.text) or _state(wanted.text, request=True))
                    or _UNSET.search(current) and _value_conflict(wanted.text, row.text) == "unknown"):
                return Passage(start, row.end, unbound=True, withhold=True)
            if independent and relation == "same" and not row.update_end:
                return Passage(row.update, row.end, ranked=True, scoped=True)
        if row.end - start > maximum >= row.end - row.update and independent:
            start = row.update
        return Passage(start, row.end, unbound=True, ranked=True, scoped=True)
    relation = top.relation if len(possible) == 1 and wanted.direction else None
    if relation == "same" and wanted.direction == "support" and _UNSET.search(row.text):
        # An explicit absence can cover the subject in the non-coverage
        # index. Only an identical subject prefix may identify this weak lead.
        state = _state(row.text)
        if (state and state[0] in {"자료", "기록"} and state[1]
                and (subject := re.fullmatch(r"(.+)\s+\S+\s+\S+", body[row.start:row.end]))
                and len(_words(_norm(subject[1]))) >= 2 and wanted.text.startswith(_norm(subject[1]) + " ")):
            return Passage(row.start, row.end, unbound=True, title=(row.start, row.start + subject.end(1)),
                           implicit_subject=True, ranked=True, local_match="record_limit")
    if (relation == "unknown" and wanted.direction == "refute" and _NEGATED_EVENT.search(row.text)
            and not NEGATED.search(wanted.text)):
        relation = "uncertain"  # The event is denied even if no time can be supplied.
    if (relation == "unknown" or wanted.direction == "support" and relation == "different"
            or wanted.direction == "refute" and relation == "same"):
        return Passage(row.start, row.end, unbound=True, withhold=True)
    if wanted.direction == "refute" and _ESCAPED_LEAD.match(row.text):
        return Passage(start, row.end, unbound=True)
    if (wanted.direction != "support" and len(candidates) == 1 and len(body) > maximum
            and len(wanted.words & _words(row.text)) >= 2 and not _UNSET.search(row.text)
            and (top.relation == "different" or _WEEKDAY.search(wanted.text) and _NEGATED_EVENT.search(row.text)
                 or "세" in wanted.units and _PERMISSION.search(row.text) and NEGATED.search(row.text))):
        scoped = True  # A heading or repeated background may otherwise displace the contrary statement.
    followup = STATEMENTS.search(row.text)
    if (relation == "uncertain" or row.end - row.start > 2000
            or scoped and wanted.title and wanted.dimensions["edition"] and not _dimensions(row.text)["edition"]
            or followup and _REVISION.search(row.text[followup.end():])):
        return Passage(start, row.end, unbound=True, implicit_subject=dependent, ranked=True, scoped=scoped)
    linked = None
    if top.local_match and len(possible) == 1 and (
            len(candidates) > 1 or wanted.units.keys() & _MEASURE_FIELD.keys()):
        linked = "stated_condition"
    elif top.score >= 12 and _quantity_correction(wanted, row.text):
        linked = "quantity_correction"
    distinct = len(possible) == 1 and (scoped or len(candidates) > 1 and top.score >= 12)
    # Discarded table rows cannot justify narrowing to one incidental prose hit.
    if not linked and not distinct:
        if len(body) <= maximum or len(candidates) == 1 and not top.local_match:
            return fallback
        if len(possible) == 1 and wanted.units and any("|" in rows[c.position].text for c in candidates):
            return fallback
    return Passage(start, row.end, unbound=disputed, ranked=True, local_match=linked, scoped=scoped,
                   implicit_subject=dependent)


def korean_passage(plan, body, alignment=None, *, maximum=1200, expired=None):
    if (not body or len(body) > 64_000 or len(plan.raw_query) > 240
            or plan.must_include or plan.exclude_terms or plan._context_text or plan.profile_aliases
            or plan.entity_type != "any" or plan.scope_request.kinds - {"source_role", "event_edition", "event_session"}):
        return None
    query = _norm(plan.raw_query)
    scope = plan.scope_request
    if scope.kinds - {"source_role"} and (
            scope.excluded or scope.pairs or scope.conflicts or len(scope.kinds) != 1 or len(_ROUND.findall(query)) != 1):
        return None
    if (not re.search("[가-힣]", query) or plan.comparison_requested and not _CHECK_ONE.search(query)
            or _WORK_MARK.search(query) and multiple_roles(query)
            or len({_time_field(v) for v in re.findall(_VERB, _SUBJECT.sub(" ", query))}) > 1
            or expired and expired()):
        return None
    cache = plan._passage_cache
    scan = cache.get(body) or _Scan()
    if (alignment is not None and ("<" in body or "~" in body) and _WORK_MARK.search(query)
            and (visible := plan._work_window(body, expired))):
        return visible
    try:
        literal = _literal_passage(plan, body, alignment, maximum, scan, expired)
        selected = literal
        if (not literal and maximum and not plan.word_question
                and (not plan.navigation_requested or _ONLY.search(query) or _AGAINST.search(query))):
            selected = _contrast(plan, body, maximum, scan, expired)
            if selected and selected.unbound and not selected.ranked:
                # A different topic cannot become a preferred quotation.
                if alignment is not None or _literal_passage(plan, body, {}, maximum, scan, expired):
                    selected = None
        if expired and expired():
            return None
        if scan.rows is not None and len(cache) < 12:
            cache[body] = scan
        return selected
    except _Expired:
        return None
