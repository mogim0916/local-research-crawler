"""Explicitly conflicting subjects in short Korean activity notices."""

import re
from typing import NamedTuple
import unicodedata

from ._korean_claim import (
    COORDINATE, COPULA, NEGATED as _NEGATED, QUOTE, SOURCE_LEAD, STATEMENTS as _STATEMENTS,
    asserted_quote, prose,
)
from ._korean_institution import _PUBLIC_BODY, _SOURCE, _WORK_DELIMITERS, _WORK_MARK, conflicting_publisher


_MULTIPLE = re.compile(
    r"구별|차이|다른|달리|여러|각각|모두|또는|그리고| 및 |[과와] |부터|까지|관련|대신|말고|빼고"
)
_COMPARISON = re.compile(r"비교|대조")
_UNCERTAIN = re.compile(
    r"정정|수정|변경|취소|연기|중단|휴[관무점장]|제외|예외|미정|미확정|추후|오류|오타|틀린|틀렸|잘못|불일치|무효|예시"
    r"|[0-9] *(?:년|월|일)|[0-9]{1,4}[./-][0-9]|이번 *주|다음 *주|지난 *주"
)
_REFERENCE = re.compile(r"(?:이|그|위|앞|기존|해당) *(?:내용|설명|공지|안내|문구|정보|일정)")
_CLOCK = re.compile(
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *)?(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열[한두]?)"
    r" *시(?: *(?:반|[0-5]?[0-9]분))?(?=에|부터|까지|입|이|[ .。!]|$)|"
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *(?:0?[1-9]|1[0-2])|[01]?[0-9]|2[0-3])"
    r"(?::[0-5][0-9](?![0-9])|시(?!간)(?: *(?:반|[0-5]?[0-9]분))?(?! *[0-9]))"
)
_TIME_FIELD = r"(?:(?:시작|운영|종료|진행|이용|관람|개장|개관) *)?시(?:간표?|각)"
_TIME = re.compile(_TIME_FIELD + r"|몇 *시(?!간)")
_WHEN = re.compile(_TIME.pattern + r"|언제")
_WEEKDAY = re.compile(r"(?<!\S)(?:매주 *)?([월화수목금토일]요일)(?:에는?|마다|은|의)?(?= |$)")
_SCHEDULE = re.compile(r"요일|[0-9] *[:시]|오[전후]|시각|시간|" + _CLOCK.pattern)
_DAY_GROUP = re.compile(r"평일|주중|주말|공휴일|매일|다른 *날|[월화수목금토일] *[,·ㆍ/~∼～–—-]|\([월화수목금토일]\)")
_CLOSED = re.compile(
    r" (?:(?:(?:진행|운영|개최|실시)하지|열리지) 않(?:습니다|는다|아요)|미운영(?:입니다)?)[.。!]?$"
)
_VENUE_DAY = r"(?:(?:매주 )?([월화수목금토일]요일(?:에?만|에는?)?) )?"
_VENUE_HEAD = re.compile(_VENUE_DAY + r"((?:[가-힣]{1,20} ){0,3}?[가-힣]{1,20})[은는이가] " + _VENUE_DAY)
_VENUE = re.compile(r"[가-힣0-9 ]{1,45}에서 (?:열립니다|진행합니다|모입니다|출발합니다|열린다|진행한다)[.。!]?$")
_LINKED = re.compile(r"(?<!\w)단[ ,，]|다만|그날|같은 (?:장소|시각|시간)|왕복|순환|경유|정오|자정")

_KIND = r"(교실|산책|수업|모임|체험|탐방|강좌|강연|워크숍|실습|기행|투어)"
_ACTIVITY = re.compile(r"([가-힣]{2,20}) " + _KIND + r"(?:의|[은는]|에(?:서)?는?)? ")
_COMPACT_ACTIVITY = re.compile(r"([가-힣]{2,20})" + _KIND)
_GENERIC = frozenset(
    "어린이 유아 가족 청소년 성인 일반 초등 학생 주말 평일 야간 특별 정규 체험 문화 교육 전통 프로그램".split()
)
_PLACE = re.compile(r"(?:(?:집결|집합|모임|모이는|만나는) *(?:장소|곳)|장소)")
_MEET = re.compile(r"어디(?:에서|서|에)? (?:모이|만나|집결|집합)")
_SUPPLIES = re.compile(r"(?:(?:필요한|챙길|가져갈|지참할|개인) )?(?:준비물|지참물|준비 *물품)")
_FACILITY = re.compile(r"([가-힣]{2,20}(?:관|교육원|문화원|센터|학교))(?:에서는|에서|에|의|이|가|은|는)?")
_NOTICE_LEAD = re.compile(r"^(?:공지문?|안내문?|자료)에서? ")


def _without_source(text):
    first, _, rest = text.partition(" ")
    source = _SOURCE.fullmatch(first) or _PUBLIC_BODY.fullmatch(first) or _FACILITY.fullmatch(first)
    return (source[1], rest) if source else (None, text)


def _one_statement(body, cue):
    # Do not join a heading, a neighbouring time or another article to this field.
    found = None
    for part in _STATEMENTS.split(body):
        if cue.search(part):
            part = part.strip()
            if (found or len(part) > 300 or part.startswith("#")
                    or re.search(r"[?？]", part) or _NEGATED.search(part)):
                return None
            found = part
        elif _REFERENCE.search(part) and _NEGATED.search(part):
            return None
    return found


def _scheduled_subject(prefix):
    prefix = re.sub(_TIME_FIELD + r"[은는]?$", "", prefix.strip(" :：")).strip()
    day = _WEEKDAY.search(prefix)
    if not day or day.start() and day.end() != len(prefix):
        return None
    event = re.sub(r"[은는의을를]$", "", _WEEKDAY.sub("", prefix).strip())
    if len(event) >= 2 and re.fullmatch(r"[가-힣]{1,20}(?: [가-힣]{1,20}){0,3}", event):
        return day[1], event.replace(" ", "")


def _weekday_conflict(query, body, statement):
    if query.count("요일") != 1 or body.count("요일") != 1 or _DAY_GROUP.search(body):
        return None
    clocks = list(_CLOCK.finditer(statement))
    if len(clocks) == 2:
        if not re.fullmatch(r" *(?:[-~∼～–—]|부터) *", statement[clocks[0].end():clocks[1].start()]):
            return None
    elif len(clocks) != 1:
        return None
    requested = _scheduled_subject(query[:_TIME.search(query).start()])
    observed = _scheduled_subject(statement[:clocks[0].start()])
    if requested and observed and requested[0] != observed[0] and requested[1] == observed[1]:
        return "activity_weekday_mismatch"
    return None


def _exclusive_venue(day, event, body):
    # "Only on X" must modify the event itself, not registration or a nearby class.
    if not re.search(r"요일에?만", body) or body.replace(" ", "").count(event) != 1:
        return None
    conflict = False
    for sentence in _STATEMENTS.split(body):
        sentence = sentence.strip()
        if not sentence.startswith("#") and _DAY_GROUP.search(sentence):
            return None
        if day not in sentence and not _VENUE.search(sentence):
            continue
        head = _VENUE_HEAD.match(sentence)
        if (not head or sentence.count("요일") != 1 or not (weekday := head[1] or head[3])
                or _NEGATED.search(sentence) or re.search(r"[을를은는] ", sentence[head.end():])
                or not _VENUE.fullmatch(sentence[head.end():])):
            return None
        if head[2].replace(" ", "") == event:
            conflict = weekday.endswith("만") and day not in weekday
        elif any(word in event for word in head[2].split()):
            return None  # A shortened name may still designate the same event.
    return "activity_weekday_mismatch" if conflict else None


def _opposite_route(requested, observed, compact):
    for leaving, arriving in ((requested, observed), (observed, requested)):
        origin = re.fullmatch(r"([가-힣]{2,20})에서(?:나오는|떠나는|출발하는)([가-힣]{1,12}?)[이가]?", leaving)
        if (origin and compact.count(origin[1]) == compact.count(origin[2]) == 1
                and re.fullmatch(rf"{origin[1]}(?:으로|로|에)?(?:들어)?가는{origin[2]}[이가]?", arriving)):
            return True
    return False


def _notice_conflict(query, body, field):
    """Check a single event and its predicate even in a notice with other subjects."""
    if (field is _SUPPLIES or query.count("요일") != 1 or _LINKED.search(body) or _LINKED.search(query)
            or re.search(r"[?？]", body) or len(_STATEMENTS.split(query)) > 2
            or _REFERENCE.search(body) and _NEGATED.search(body)):
        return None
    query = SOURCE_LEAD.sub("", query)
    cue = _WHEN.search(query) if field is _TIME else re.search(r"어디|장소", query)
    if not cue or not (requested := _scheduled_subject(query[:cue.start()])):
        return None
    day, event = requested
    if field is _PLACE:
        return _exclusive_venue(day, event, body)
    if _DAY_GROUP.search(body) or body.count(day) != 1:
        return None
    sentence = _one_statement(body, _CLOCK)
    if not sentence:
        if re.match(r"몇 *시에 시작|시작 *시[간각]", query[cue.start():]):
            return _mixed_starts(query, body, day, event)
        return None
    clock = _CLOCK.search(sentence)
    observed = _scheduled_subject(sentence[:clock.start()])
    if not observed or _CLOCK.search(sentence, clock.end()):
        return None
    tail = sentence[clock.end():]
    compact = body.replace(" ", "")
    if day == observed[0]:
        if (body.count("요일") == 1 and _opposite_route(event, observed[1], compact)
                and re.fullmatch(r"에 (?:출항|출발)(?:합니다|한다)[.。!]?", tail)):
            return "activity_topic_mismatch"
    # A closure alone is useful. Only withhold the mixed passage if the
    # sole start time belongs to another day and the closure names this event.
    elif (observed[1] == event and compact.count(event) == 2
          and re.fullmatch(r"에 (?:시작합니다|시작한다|열립니다|열린다)[.。!]?", tail)):
        for part in _STATEMENTS.split(body):
            if (closed := _CLOSED.search(part)) and _scheduled_subject(part[:closed.start()]) == requested:
                return "activity_weekday_mismatch"
    return None


def _distinct_activities(requested, observed, query, compact_body):
    # A longer title or a shared stem may designate the same class.
    if (not requested or not observed or requested[2] != observed[2]
            or requested[1] in _GENERIC or observed[1] in _GENERIC):
        return False
    topic = requested[1]
    # A source or modifier joined to the topic by space folding is not its name.
    return (topic in query and topic not in compact_body and observed[1] not in query
            and not any(topic[i:i + 2] in observed[1] for i in range(len(topic) - 1)))


def _topic_conflict(query, body, statement, field):
    requested, observed = _ACTIVITY.match(query), _ACTIVITY.match(statement)
    if (not _distinct_activities(requested, observed, query, "".join(body.split()))
            or "요일" in query or "요일" in body or body.count(requested[2]) != 1):
        return None
    target = query[requested.end():]
    if not (field.match(target) or field is _PLACE and _MEET.match(target)):
        return None
    # The value must belong to the named activity itself. A nearby occurrence
    # of a field name or another activity of the same kind is insufficient.
    rest = statement[observed.end():]
    label = field.match(rest)
    if label and re.match(r"(?:[은는] | *[:：] *)[가-힣0-9]", rest[label.end():]):
        return "activity_topic_mismatch"
    return None


_GROUP = re.compile(r"(?<!\S)([가-힣A-Za-z0-9]{1,12}반)(?:[은는이가의]|에서)?(?= |$)")
_SUBJECT_END = re.compile(r"(?: (?:참가자|참여자|수강생)들?[은는이가]| 때는?|에서는?|[은는이가의])$")
_VERB = r"(?:시작|종료|진행|개최|출발|집결|집합)"
_ACTION = re.compile(
    rf" ({_VERB}(?:한다|합니다|된다|됩니다|하|되)"
    r"|모(?:인다|입니다|이)|만(?:난다|납니다)|열(?:린다|립니다))$"
)
_VALUE = r" (?P<value>[가-힣0-9: ]{1,50})"
_QUOTED_VALUE = re.compile(
    rf"(?<= )({_WORK_MARK.pattern})([가-힣0-9: ]{{1,50}})({_WORK_MARK.pattern})"
    rf"(?=$|{COPULA.pattern}|(?:에서?|으?로)(?: |$))"
)
_LABEL = re.compile(rf"(.+?) (주제|{_PLACE.pattern}|(?:진행|개최) *장소|{_VERB} *시[간각])[은는이가]" + _VALUE)
_SHORT_LABEL = re.compile(r"([가-힣0-9]+(?:요일|반)[은는])" + _VALUE)
_LOCATION = re.compile(r"(.+(?:때|에서|[은는이가])) ([가-힣0-9 ]{1,45}?)(?:에서|에|으로|로)")
_HOURS = {h: i for i, h in enumerate("한 두 세 네 다섯 여섯 일곱 여덟 아홉 열 열한 열두".split(), 1)}


class _Notice(NamedTuple):
    event: str
    day: str | None
    group: str | None
    field: str
    value: str | set[int]

    def compatible_value(self, other):
        if isinstance(self.value, set):
            return not self.value.isdisjoint(other.value)
        return self.value in other.value or other.value in self.value


def _minutes(clock):
    """An unqualified 1–12 may denote either half of the day."""
    token = clock.replace(" ", "").replace(":", "시")
    before, _, after = token.partition("시")
    period = re.match(r"오[전후]|저녁|아침|밤|낮", before)
    hour = before[period.end():] if period else before
    hour = _HOURS[hour] if hour in _HOURS else int(hour)
    minute = 30 if after == "반" else int(after.rstrip("분") or 0)
    if not 1 <= hour <= 12:
        return {hour * 60 + minute}
    early = hour % 12 * 60 + minute
    if not period:
        return {early, early + 720}
    am = period[0] in {"오전", "아침"} or period[0] == "밤" and hour == 12
    return {early if am else early + 720}


def _time_field(stem):
    if stem in {"개최", "진행"}:
        stem = "시작"
    if stem == "집합":
        stem = "집결"
    return stem + " 시각"


def _notice_value(part, shared, previous, request):
    # Only remove a matching pair around a single local value, never a sentence.
    if quoted := _QUOTED_VALUE.search(part):
        if _WORK_DELIMITERS.get(quoted[1]) != quoted[3]:
            return None
        part = part[:quoted.start()] + quoted[2] + part[quoted.end():]
    field = None
    if label := _LABEL.fullmatch(part):
        field = label[2]
        if field.endswith(("시간", "시각")):
            field = _time_field(field[:2])
        elif field == "장소" or field.startswith(("진행", "개최")):
            field = "개최 장소"
        elif field != "주제":
            field = "집결 장소"
    elif previous and not shared and (label := _SHORT_LABEL.fullmatch(part)):
        field = previous.field
    if field:
        value = label["value"] if request else COPULA.sub("", label["value"])
        if value in {"미확인", "미공개", "비공개", "미발표", "미상", "불명"}:
            return None
        if field.endswith("시각"):
            if _CLOCK.fullmatch(value):
                return label[1], field, _minutes(value)
            return None
        return label[1], field, value.replace(" ", "")
    if not (action := _ACTION.search(part) or shared):
        return None
    stem = action[1][:2]
    if stem.startswith(("모", "만", "집합")):
        stem = "집결"
    elif stem.startswith("열"):
        stem = "개최"
    part = _ACTION.sub("", part)
    if clock := _CLOCK.search(part):
        if part[clock.end():] == "에":
            return part[:clock.start()].strip(), _time_field(stem), _minutes(clock[0])
    elif location := _LOCATION.fullmatch(part):
        prefix, place = location.groups()
        if day := _WEEKDAY.match(place):
            prefix += " " + day[0]
            place = place[day.end():]
        if stem == "진행":
            stem = "개최"
        return prefix, stem + " 장소", place.replace(" ", "")


def _notices(sentence, *, request=False):
    """Share the event or the final verb only within one coordinated sentence."""
    if len(sentence) > 400 or _NEGATED.search(sentence) or _COMPARISON.search(sentence):
        return []
    notices = []
    shared = _ACTION.search(sentence)
    for part in COORDINATE.split(sentence):
        if not (found := _notice_value(part, shared, notices[-1] if notices else None, request)):
            return []
        prefix, field, value = found
        days = _WEEKDAY.findall(prefix)
        groups = _GROUP.findall(prefix)
        if len(days) > 1 or len(groups) > 1:
            return []
        weekday = days[0] if days else None
        group = groups[0] if groups else None
        event = _SUBJECT_END.sub("", _GROUP.sub("", _WEEKDAY.sub("", prefix)).strip()).replace(" ", "")
        if notices and (weekday or group):
            event = event or notices[-1].event
        if not value or not re.fullmatch("[가-힣0-9]{2,60}", event) or "요일" in event:
            return []
        if group and not weekday and notices and notices[-1].event == event:
            weekday = notices[-1].day
        notices.append(_Notice(event, weekday, group, field, value))
    return notices


def _mixed_starts(query, body, day, event):
    """Every clock must have a named class and weekday of its own."""
    requested = _COMPACT_ACTIVITY.fullmatch(event)
    if not requested or not (clocks := _CLOCK.findall(body)):
        return None
    other_day = other_class = False
    count = 0
    for sentence in prose(body):
        if not _SCHEDULE.search(sentence):
            continue
        if not (items := _notices(sentence)):
            return None
        for item in items:
            if item.field != "시작 시각" or not item.day or item.group:
                return None
            count += 1
            if item.day == day:
                if not _distinct_activities(requested, _COMPACT_ACTIVITY.fullmatch(item.event), query, item.event):
                    return None
                other_class = True
            elif item.event == event:
                other_day = True
    if other_day and other_class and count == len(clocks):
        return "activity_weekday_mismatch"


def _declared_conflict(claim, body, source):
    claim = _NOTICE_LEAD.sub("", claim)
    requested = _notices(claim, request=True)
    if len(requested) != 1:
        return None
    wanted = requested[0]
    compact = "".join(body.split())
    reason = None
    for sentence in prose(body):
        publisher, statement = _without_source(sentence)
        if source and publisher and publisher != source:
            return None
        observed = _notices(_NOTICE_LEAD.sub("", statement))
        if not observed:
            if (_REFERENCE.search(sentence) and _NEGATED.search(sentence)
                    or wanted.event in sentence.replace(" ", "")
                    and (not wanted.day or wanted.day in sentence or _NEGATED.search(sentence))):
                return None
            continue
        for item in observed:
            if item.field != wanted.field:
                continue
            if item.event != wanted.event:
                if (wanted.day and item.day == wanted.day and wanted.group == item.group
                        and wanted.compatible_value(item)
                        and _distinct_activities(_COMPACT_ACTIVITY.fullmatch(wanted.event),
                                               _COMPACT_ACTIVITY.fullmatch(item.event), claim, compact)):
                    reason = "activity_topic_mismatch"
                continue
            if wanted.day and not item.day or wanted.group and not item.group:
                return None
            if wanted.day and item.day != wanted.day:
                reason = reason or "activity_weekday_mismatch"
                continue
            if (not wanted.group or wanted.group == item.group) and wanted.compatible_value(item):
                return None
            reason = "activity_topic_mismatch"
    return reason


def activity_conflict(query: str, body: str) -> str | None:
    """Only a single quotation target and an explicit competing assertion qualify."""
    if len(query) > 240 or len(body) > 64_000:
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (not QUOTE.search(query) or _MULTIPLE.search(query) or _NEGATED.search(query)
            or _COMPARISON.search(query) or _UNCERTAIN.search(query)):
        return None
    source, query = _without_source(query)
    claim = asserted_quote(query)
    if not claim and not re.fullmatch(r"[가-힣 .?!。！？]+", query):
        return None
    fields = [cue for cue in (_TIME, _PLACE, _SUPPLIES) if cue.search(query)]
    if "요일" in query and "언제" in query and _TIME not in fields:
        fields.append(_TIME)
    if (_MEET.search(query) or "요일" in query and "어디" in query) and _PLACE not in fields:
        fields.append(_PLACE)
    if not claim and len(fields) != 1:
        return None
    body = re.sub(r"[ \t]+", " ", unicodedata.normalize("NFC", body))
    if (_UNCERTAIN.search(body) or re.search(r"[|\x00\[\]<>\x60]", body)
            or conflicting_publisher(body, source)):
        return None
    if claim:
        return _declared_conflict(claim, body, source)
    field = fields[0]
    if _COMPARISON.search(body) or sum(bool(field.search(part)) for part in _STATEMENTS.split(query)) > 1:
        return None
    if conflict := _notice_conflict(query, body, field):
        return conflict
    statement = _one_statement(body, _SCHEDULE if field is _TIME else field)
    if not statement:
        return None
    publisher, statement = _without_source(statement)
    if source and publisher and publisher != source:
        return None
    if field is _TIME:
        return _weekday_conflict(query, body, statement) if _TIME.search(query) else None
    return _topic_conflict(query, body, statement, field)
