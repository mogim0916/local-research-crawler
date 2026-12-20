"""Choose a complete, source-local statement for one Korean reading request.

These are offsets into the original source. A matching subject can identify a
useful lead even when its requested field belongs only to a different subject.
The existing document and section checks still decide eligibility.
"""

import re
from typing import NamedTuple
from unicodedata import normalize

from ._korean_activity import (
    _CLOCK, _DEADLINE_BODY_RE, _DEADLINE_QUERY_RE, _DEADLINE_SOURCE_LEAD, _LABEL_DEADLINE_KIND,
    _LABEL_DEADLINE_BODY_RE, _NAMED_DEADLINE, _NOTICE_LEAD, _RAIN, _WEEKDAY, _is_org_name,
    _local_source, _minutes, _notices, _rain_notice, _request_source, _separate_deadline, _time_field,
)
from ._korean_claim import (
    EVENT_CHECK, STATEMENTS, _ELIG_BODY_CLAIM, _ELIG_CLAIM, _ELIG_SOURCE_LEAD, _ELIG_VENUE,
    _REPORT, _eligibility_polarity, _separate_eligibility, event_quote_claim,
)
from ._korean_institution import _WORK_DELIMITERS, _WORK_MARK
from ._korean_work_credit import (
    _CREDIT_TITLE, _OPEN_ROLE, _ROLE_NAMES, _UNKNOWN_CREDIT, _assignments, work_evidence,
)
from .query_polarity import denied_spans


class Passage(NamedTuple):
    start: int
    end: int
    unbound: bool = False
    title: tuple[int, int] | None = None
    implicit_subject: bool = False


class _Sentence(NamedTuple):
    start: int
    end: int
    text: str


_MARKUP = re.compile(r"[|\x00\[\]<>\x60]|^ {0,3}(?:~{3}|===|---)|^(?: {4}|\t)", re.M)
_MULTI = re.compile(r"비교|대조|차이|각각|모두|둘 다|또는|말고|제외| 및 ")
_OPEN_DEADLINE = re.compile(
    r"^([가-힣0-9 ]{2,40}?)(?:[은는이가] (?:몇 *시|언제)에? 마감|"
    r" 마감(?: *시[각간])?[은는이가]? (?:몇 *시|언제))"
)
_FOLLOWUP = re.compile(
    r"^(?:단[ ,，]|다만|예외|참고|주의|유의|하지만|그러나|※|정정|수정|변경|이[는 ]|위 |앞서 |해당 |"
    r"기존 |이전 |종전 |실제로? |잘못|바로잡|정확히|보호자|부모|선착순|사전 [등예]|"
    r"(?:매주 )?(?:[월화수목금토일]요일|주말|평일|공휴일)(?:에만|에는|만) )"
    r"|에 한해|경우에는|정정합|연장합|철회합|무효입|사실과 다릅"
)
_CONDITION = re.compile(r"정정 전|변경 전|이전 안내|기존 안내|예시|가정|경우에만|에 한해")
_KIND = re.compile(r"(.{2,36}) (" + _LABEL_DEADLINE_KIND + r")")
_FEE_QUESTION = re.compile(
    r"(?<!\w)(주간|야간|낮|밤) ([가-힣0-9 ]{1,30}?)(?: (?:관람|입장|이용))?[은는이가] (?:무료|유료)"
)
_OTHER = {"주간": "야간", "야간": "주간", "낮": "밤", "밤": "낮"}
_FEE = re.compile(r"무료|유료|요금|입장료|관람료|이용료|가격|[0-9][0-9,]{0,16}[천만]? *원")
_DAY_QUESTION = re.compile(
    r" ([가-힣0-9 ]{2,40}?)[은는이가의] (?:장소[는가]? )?"
    r"(몇 *시|언제|어디|열리(?:는지|나요|니|냐)|진행하(?:는지|나요))(?:에? (시작|종료|출발|집결|집합))?"
)
_CLOSED = re.compile(r"(?:정기 )?휴[관장무점](?:입니다|이다|합니다|한다)?$")
_UNAVAILABLE = re.compile(
    r"(?:취소|연기|중단|휴[관장무]|미정|미확정)(?:입니다|이다|[합됩]니다|(?:됐|되었|했)(?:습니다|다))?$"
    r"|(?:열리지|진행하지) 않(?:습니다|는다)$"
)
_FEE_LABEL = re.compile(r"^(?:관람료|입장료|요금|이용료)[은는이가:： ]")
_TIME_LABEL = re.compile(r"(시작|종료|출발|집결|집합) 시[각간][은는이가] (?:"
                         + _CLOCK.pattern + r")(?:입니다|이다)?")
_END = re.compile(STATEMENTS.pattern + r"|\Z")


def _norm(text):
    return " ".join(normalize("NFC", text).split())


def _topic(subject):
    # Spaces may vary inside a name. A topic or subject particle still has
    # to end a word, so a longer programme name cannot lend its predicate.
    return re.compile(" ?".join(map(re.escape, subject)) + r"[은는이가도] ")


def _sentences(body):
    # Find all boundaries *before* NFC or whitespace normalization. Neither
    # decomposed syllables nor CRLF can then change the returned positions.
    left = 0
    for split in _END.finditer(body):
        if raw := body[left:split.start()].strip():
            start = body.index(raw, left, split.start())
            yield _Sentence(start, start + len(raw), _norm(raw).rstrip(".。!"))
        left = split.end()


def _one(rows, hits, *, unbound=False, title=None, include_label=False, implicit_subject=False):
    # Multiple independent reports (including contradictory timings) cannot
    # be resolved by choosing the first occurrence or the more literal value.
    adjacent_dispute = unbound and len(hits) == 2 and hits[1] == hits[0] + 1
    if len(hits) != 1 and not adjacent_dispute:
        return None
    start, end = hits[0], hits[-1]
    if start and (include_label or not rows[start - 1].text.startswith("#")
                  and _CONDITION.search(rows[start - 1].text)):
        start -= 1
    while (end + 1 < len(rows) and not rows[end + 1].text.startswith("#")
           and _FOLLOWUP.search(rows[end + 1].text)):
        end += 1
    return Passage(rows[start].start, rows[end].end, unbound, title, implicit_subject or bool(title))


def _deadline(query, body, rows, fits):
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
    for idx, row in enumerate(rows):
        publisher, text = _local_source(row.text, org)
        if org and publisher and publisher != org:
            continue
        compact = text.replace(" ", "")
        if text.startswith("#") or direct and idx == direct[-1] + 1 and _FOLLOWUP.search(text):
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


def _period_fee(query, body, rows, wanted):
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
    for idx, row in enumerate(rows):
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


def _weekday(query, body, rows):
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
    for idx, row in enumerate(rows):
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


def _eligibility(query, rows):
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
    for idx, row in enumerate(rows):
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


def _work(query, body, rows, alignment, fits):
    if (len(_WORK_MARK.findall(query)) != 2 or not (work := _CREDIT_TITLE.search(query))
            or _WORK_DELIMITERS.get(work[1]) != work[3]):
        return None
    question = _OPEN_ROLE.match(query[work.end():].strip())
    if len(_OPEN_ROLE.findall(query)) > 1:
        return None
    role = _ROLE_NAMES.get(question[1], question[1]) if question else None
    target = work[2].replace(" ", "")
    hits, context = [], None
    for idx, row in enumerate(rows):
        if len(hits) > 1:
            return None
        if row.text.startswith("#") or len(row.text) > 400 or re.search(r"[?？]", row.text):
            continue
        if (question and (unknown := _UNKNOWN_CREDIT.match(row.text))
                and _ROLE_NAMES.get(unknown[1], unknown[1]) == role):
            if idx and (title := _previous_title(body, rows[idx - 1], row, target, role)):
                context = title
                hits.append(idx)
            continue
        if (not (title := _CREDIT_TITLE.search(row.text)) or title[2].replace(" ", "") != target
                or _WORK_DELIMITERS.get(title[1]) != title[3] or len(_WORK_MARK.findall(row.text)) != 2):
            continue
        if alignment.get("refutation_sense_negation"):
            if any(kind == "sense_negation" for _, _, kind in denied_spans(row.text)):
                hits.append(idx)
        elif question:
            unknown = _UNKNOWN_CREDIT.match(row.text[title.end():].strip().removeprefix("의 "))
            if (unknown and _ROLE_NAMES.get(unknown[1], unknown[1]) == role
                    or any(t == target and c.role == role for t, c in _assignments(row.text))):
                hits.append(idx)
        elif alignment.get("work_condition") and work_evidence(query, row.text).bound:
            hits.append(idx)
    if not context and fits and len(_WORK_MARK.findall(body)) <= 2:
        return None
    # An additive role question ("작가도") may depend on two adjacent,
    # explicitly labelled media of the same title. Keep that comparison
    # together, without admitting a different work or a different role.
    comparison = False
    if len(hits) == 1 and hits[0] and (alignment.get("work_credit") or "").endswith("도"):
        prior, current = rows[hits[0] - 1:hits[0] + 1]
        if "\n" not in body[prior.end:current.start] and len(prior.text) <= 400:
            a, b = _assignments(prior.text), _assignments(current.text)
            if len(a) == len(b) == 1 and a[0][0] == b[0][0] == target:
                left, right = a[0][1], b[0][1]
                comparison = left.role == right.role and None not in (left.kind, right.kind) and left.kind != right.kind
    return _one(rows, hits, title=context, include_label=comparison)


def _rain(query, body, rows, fits):
    source, request = _request_source(query, normalize("NFC", body))
    claim = event_quote_claim(request)
    report = _REPORT.fullmatch(request) if EVENT_CHECK.search(request) else None
    wanted = _rain_notice(_NOTICE_LEAD.sub("", claim or (report[1] if report else "")))
    if not wanted or fits and sum(bool(_RAIN.search(row.text)) for row in rows) < 2:
        return None
    hits = []
    for idx, row in enumerate(rows):
        publisher, text = _local_source(row.text, source)
        if source and publisher and publisher != source:
            continue
        if (notice := _rain_notice(text)) and notice[0] == wanted[0]:
            if claim and notice[1] != wanted[1]:
                return None
            hits.append(idx)
    return _one(rows, hits)


def korean_passage(plan, body, alignment=None, *, maximum=1200):
    """A unique complete notice, or None to leave ordinary retrieval alone.

    The document pass needs only the fields that can be unbound. On selection
    we also know which work checks and refutation readings actually passed.
    """
    if (not body or len(body) > 64_000 or len(plan.raw_query) > 240
            or plan.must_include or plan.exclude_terms or plan._context_text or plan.profile_aliases
            or plan.entity_type != "any"):
        return None
    query = _norm(plan.raw_query)
    fee = _FEE_QUESTION.search(query)
    work = _WORK_MARK.search(query)
    if work:
        if not alignment or not (_OPEN_ROLE.search(query) or alignment.get("work_condition")
                                 or alignment.get("refutation_sense_negation")):
            return None
    elif not fee and "마감" not in query:
        if alignment is None or not (_RAIN.search(query) or re.search(r"요일|참여|입장", query)):
            return None
    if (plan.scope_request.kinds - {"source_role"} or plan.navigation_requested
            or _MULTI.search(query) or _MARKUP.search(body)):
        return None
    fits = len(body) <= maximum
    rows = list(_sentences(body))
    if work:
        return _work(query, body, rows, alignment, fits)
    if "마감" in query:
        return _deadline(query, body, rows, fits)
    if fee:
        return _period_fee(query, body, rows, fee)
    if _RAIN.search(query):
        return _rain(query, body, rows, fits)
    if "참여" in query or "입장" in query:
        return _eligibility(query, rows)
    if not fits or sum(row.text.count("요일") for row in rows) > 1:
        return _weekday(query, body, rows)
