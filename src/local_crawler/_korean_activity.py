"""Explicitly conflicting subjects in short Korean activity notices."""

import re
from typing import NamedTuple
import unicodedata

from ._korean_claim import (
    COORDINATE, COPULA, EVENT_CHECK, EVENT_COPY, NEGATED as _NEGATED, QUOTE, SOURCE_LEAD,
    STATEMENTS as _STATEMENTS, event_quote_claim, prose, split_fenced_and_blockquotes,
)
from ._korean_institution import _PUBLIC_BODY, _SOURCE, _WORK_DELIMITERS, _WORK_MARK, conflicting_publisher


_MULTIPLE = re.compile(
    r"구별|차이|다른|달리|여러|각각|모두|또는|그리고| 및 |[과와] |부터|까지|관련|대신|말고|빼고"
)
_COMPARISON = re.compile(r"비교|대조")
_UNCERTAIN = re.compile(
    r"정정|수정|변경|취소|연기|중단|휴[관무점장]|제외|예외|미정|미확정|추후|오류|오타|틀린|틀렸|잘못|불일치|무효|예시"
    r"|철회|폐기|반박|반증|허위|거짓|사실과 *다|[0-9] *(?:년|월|일)|[0-9]{1,4}[./-][0-9]|다음 *주|지난 *주"
)
_THIS_WEEK = re.compile(r"이번 *주")
_OTHER_PERIOD = re.compile(r"작년|지난해|지난달|내년|다음 *달")
_REFERENCE = re.compile(r"(?:이|그|위|앞|기존|해당) *(?:내용|설명|공지|안내|문구|정보|일정|주장|문장|구절)")
_EARLIER = re.compile(r"(?:이전|종전|당초|예전|기존) *(?:시각|시간|일정|안내|공지)")
_ALTERNATE = re.compile(r"^(?:지금|현재|이제|실제|(?:첫|두|다른|추가|[0-9]+) *회)")
_CLOCK = re.compile(
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *)?(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열[한두]?)"
    r" *시(?: *(?:반|[0-5]?[0-9]분))?(?=에|부터|까지|입|이|[ .。!]|$)|"
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *(?:0?[1-9]|1[0-2])|[01]?[0-9]|2[0-3])"
    r"(?::[0-5][0-9](?![0-9])|시(?!간)(?: *(?:반|[0-5]?[0-9]분))?(?! *[0-9]))"
)
_TIME_FIELD = r"(?:(?:시작|운영|종료|진행|이용|관람|개장|개관) *)?시(?:간표?|각)"
_TIME = re.compile(_TIME_FIELD + r"|몇 *시(?!간)")
_WHEN = re.compile(_TIME.pattern + r"|언제")
_WEEKDAY = re.compile(r"(?<!\S)(?:매주 *)?([월화수목금토일]요일)(?:에?만|에는?|마다|은|의)?(?= |$)")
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
_NOTICE_LEAD = re.compile(r"^(?:공지문?|안내문?|자료|(?P<schedule>일정표?|시간표))에서? ")
_NOTICE_VENUE = re.compile(r"([가-힣]{2,20}(?:마당|공방|극장|생태원|천문대|공원))(?:에서|의)? ")


def _without_source(text):
    first, _, rest = text.partition(" ")
    source = _SOURCE.fullmatch(first) or _PUBLIC_BODY.fullmatch(first) or _FACILITY.fullmatch(first)
    if (not source and (lead := _NOTICE_LEAD.match(rest)) and lead["schedule"]
            and re.fullmatch("[가-힣]{2,20}", first) and "요일" not in first):
        return first.removesuffix("의"), rest
    return (source[1], rest) if source else (None, text)


def _request_source(query, body):
    publisher, request = _without_source(query)
    # A leading place may be part of the event name. Strip it only if it also
    # introduces the notice independently of the event in the prose.
    if not publisher and (venue := _NOTICE_VENUE.match(query)):
        if re.search(rf"^#{{1,6}} +{venue[1]}(?: |$)", body, re.M):
            return venue[1], query[venue.end():]
    return publisher, request


def _local_source(sentence, source):
    if source and sentence.startswith(source):
        prefix = re.match(rf"{re.escape(source)}(?:에서는?|의)? ", sentence)
        if prefix:
            return source, sentence[prefix.end():]
    return _without_source(sentence)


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
    rf" ((?:{_VERB}[한된]|모인|만난|열린|연)다|(?:{_VERB}[합됩]|모입|만납|열립|엽)니다|{_VERB}[하되]|모이)$"
)
_RELATIVE_TIME = re.compile(rf"({_CLOCK.pattern})에 (?:({_VERB})[하되]|열리)는 ")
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
    elif stem.startswith(("열", "연", "엽")):
        stem = "개최"
    part = _ACTION.sub("", part)
    if clock := _CLOCK.search(part):
        if part[clock.end():] == "에":
            return part[:clock.start()].strip(), _time_field(stem), _minutes(clock[0])
        return None
    if stem in {"진행", "개최"} and (day := _WEEKDAY.search(part)):
        # The weekday itself can be the only value, before or after the event.
        # Do not read a final "요일에" or "요일 저녁에" as a venue.
        if re.fullmatch(r" (?:오전|오후|아침|저녁|새벽|밤|낮)에", part[day.end():]):
            part = part[:day.end()]
        subject = _WEEKDAY.sub("", part).strip()
        if (not day.start() or day.end() == len(part)) and re.search("[은는이가을를]$", subject):
            return part, "개최 요일", day[1]
    if location := _LOCATION.fullmatch(part):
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
    day = _WEEKDAY.match(sentence)
    relative = None if request else _RELATIVE_TIME.match(sentence, day.end() + 1 if day else 0)
    if relative:
        sentence = sentence[:relative.start()] + sentence[relative.end():]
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
        subject = _GROUP.sub("", _WEEKDAY.sub("", prefix)).strip()
        # Only an action can take an object. Keep the literal 을 in a name such as 마을.
        if subject.endswith(("을", "를")) and _ACTION.search(part):
            subject = subject[:-1]
        else:
            subject = _SUBJECT_END.sub("", subject)
        event = subject.replace(" ", "")
        if notices and (weekday or group):
            event = event or notices[-1].event
        if not value or not re.fullmatch("[가-힣0-9]{2,60}", event) or "요일" in event:
            return []
        if group and not weekday and notices and notices[-1].event == event:
            weekday = notices[-1].day
        notices.append(_Notice(event, weekday, group, field, value))
    # Bind a leading time modifier only to the one subject independently
    # identified by the rest of the sentence. Retain its main predicate too.
    if relative:
        if len(notices) != 1:
            return []
        field = _time_field(relative[2] or "개최")
        notices.append(notices[0]._replace(field=field, value=_minutes(relative[1])))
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


def _marked_notice(part, request):
    prefix, title, after = part
    period = ""
    # Bind a fronted clock only to an immediately following named subject.
    if clock := _CLOCK.search(prefix):
        if (prefix[clock.end():] not in {"에", "에는"} or after[:1] not in {"이", "가", "은", "는"}
                or not _ACTION.fullmatch(after[1:])):
            return None
        prefix = prefix[:clock.start()].strip()
        after = after[:1] + " " + clock[0] + "에" + after[1:]
    if prefix and not _WEEKDAY.fullmatch(prefix):
        if not (_WEEKDAY.search(after) and prefix.endswith(("에", " 동안"))):
            return None
        period = re.sub(r"(?:에| 동안)$", "", prefix).replace(" ", "")
        prefix = ""
    joiner = "" if re.match(r"[은는이가을를의] ", after) else " "
    line = (prefix + " " + title + joiner + after).strip()
    notices = _notices(line, request=request)
    if len(notices) != 1:
        return None
    item, = notices
    event = item.event
    # In an uninflected label the last syllable may be part of a noun
    # (e.g. 강의 장소). Preserve it unless 의 directly follows the title.
    if label := _LABEL.fullmatch(line):
        event = _GROUP.sub("", _WEEKDAY.sub("", label[1])).replace(" ", "")
        if event == title + "의":
            event = title
    if event.count(title) != 1:
        return None
    left, _, right = event.partition(title)
    scope = (period, left, right, item.group, item.field)
    if item.field.endswith("장소"):
        # Require the same number of labels with matching endings and only
        # one different word. A longer address can still describe this room.
        if label:
            place = label["value"] if request else COPULA.sub("", label["value"])
        elif location := _LOCATION.fullmatch(_ACTION.sub("", line)):
            place = _WEEKDAY.sub("", location[2])
        else:
            return None
        words = place.split()
        if "".join(words) == item.value:
            return (*scope, tuple(w[-1] for w in words)), item, words
    elif item.field == "개최 요일" or item.field.endswith("시각"):
        return scope, item, [item.value] if isinstance(item.value, set) else []


def marked_notices(target, source, query, body):
    if (_MULTIPLE.search(query) or _UNCERTAIN.search(query) or _UNCERTAIN.search(body)
            or _THIS_WEEK.search(query) or _EARLIER.search(body) or _LINKED.search(body)
            or body.count("요일") > 1 or len(_CLOCK.findall(body)) > 1):
        return None
    asked, read = _marked_notice(target, True), _marked_notice(source, False)
    if not asked or not read:
        return None
    scope, wanted, expected = asked
    other_scope, other, observed = read
    # A shared day and clock can identify the same slot even if titles differ.
    clock = wanted.field.endswith("시각")
    if (scope != other_scope or bool(wanted.day) != bool(other.day) or wanted.day and _DAY_GROUP.search(body)
            or target.title != source.title and not (wanted.day and clock)):
        return None
    fields = [("activity_topic_mismatch", target.title, source.title),
              ("activity_weekday_mismatch", wanted.day, other.day)]
    fields.extend(("activity_topic_mismatch", a, b) for a, b in zip(expected, observed, strict=True))
    return fields


def _declared_conflict(claim, body, source):
    claim = _NOTICE_LEAD.sub("", claim)
    requested = _notices(claim, request=True)
    if len(requested) != 1:
        return None
    wanted = requested[0]
    if wanted.field == "개최 요일":
        # A scoped listing (e.g. a weekend programme) is not a full timetable.
        for line in body.splitlines():
            if line.lstrip().startswith("#") and (
                _DAY_GROUP.search(line) or _THIS_WEEK.search(line)
                or _OTHER_PERIOD.search(line) or wanted.day in line
            ):
                return None
    compact = "".join(body.split())
    reason = None
    for sentence in prose(body):
        mentions_event = wanted.event in sentence.replace(" ", "")
        if wanted.field == "개최 요일" and mentions_event and _DAY_GROUP.search(sentence):
            return None
        if _THIS_WEEK.search(sentence) and mentions_event and ("요일" in sentence or _CLOCK.search(sentence)):
            return None
        if (_ALTERNATE.match(sentence) and isinstance(wanted.value, set)
                and any(wanted.value & _minutes(clock[0]) for clock in _CLOCK.finditer(sentence))):
            return None
        publisher, statement = _local_source(sentence, source)
        if source and publisher and publisher != source:
            return None
        observed = _notices(_NOTICE_LEAD.sub("", statement))
        if not observed:
            if (_REFERENCE.search(sentence) and _NEGATED.search(sentence)
                    or wanted.field == "개최 요일" and (wanted.day in sentence or _DAY_GROUP.search(sentence))
                    or mentions_event and (not wanted.day or wanted.day in sentence or _NEGATED.search(sentence))):
                return None
            continue
        for item in observed:
            if wanted.field == "개최 요일":
                # A qualified listing can be a session of the requested event.
                if not wanted.group and item.day == wanted.day and wanted.event in item.event:
                    return None
                if item.event != wanted.event or item.group != wanted.group:
                    continue
                if not item.day or item.day == wanted.day:
                    return None
                if item.field in {"개최 요일", "개최 장소", "시작 시각", "시작 장소"}:
                    reason = "activity_weekday_mismatch"
                continue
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


_RAIN = re.compile(r"(?<!\S)(?:비가 (?:오면|내리면|올 (?:때|경우))|우천 *(?:시|때))(?:에는?|도)?(?=[ ,，]|$)")
_RAIN_SUBJECT = re.compile(r"([가-힣0-9 ]{2,60}?)(?:에는?|[은는이가을를])")
_INDOORS = re.compile(
    r"(?<!\S)실내(?: [가-힣]{1,12})?(?:로|으로|에서) (?:자리를 |장소를 )?"
    r"(?:옮긴다|옮깁니다|옮겨진다|옮겨집니다|(?:이동|진행|개최)(?:한다|합니다|됩니다)|열립니다|열린다)$"
)
_SUSPEND = re.compile(
    r"(?<!\S)(?:(?:다음 주|다음 달|다음 날|추후)로 )?(연기|취소)(?:합니다|됩니다|한다|된다)$"
)
_RAIN_CAUTION = re.compile(
    r"정정|수정|바로잡|취소선|철회|오류|무효|다만|(?<!\w)단[ ,，]|예외|변경|작년|지난해|이전|종전|예시|"
    r"대신|오보|오기|잘못|사실이 *아|사실과 *다|[?？]"
)


def _rain_notice(sentence):
    """Read a local contingency, with the rain condition before or after its subject."""
    if len(sentence) > 200 or not (rain := _RAIN.search(sentence)):
        return None
    before = sentence[:rain.start()].strip()
    after = sentence[rain.end():].lstrip(" ,，")
    # Parse from the final action. The first apparent particle in a title
    # such as 어린이 음악회 is not the end of the subject.
    action = _INDOORS.search(after) or _SUSPEND.search(after)
    if not action or before and action.start():
        return None
    subject = _RAIN_SUBJECT.fullmatch(before or after[:action.start()].strip())
    if not subject or _MULTIPLE.search(subject[1]) or _UNCERTAIN.search(subject[1]):
        return None
    return subject[1].replace(" ", ""), "실내" if action.re is _INDOORS else action[1]


def _rain_mismatch(claim, body, source):
    """A postponement does not supply a move indoors, or establish its negation."""
    if not (wanted := _rain_notice(_NOTICE_LEAD.sub("", claim))) or _RAIN_CAUTION.search(body):
        return None
    if any(line.lstrip().startswith("#") and wanted[1] in line for line in body.splitlines()):
        return None
    competing = False
    for sentence in prose(body):
        if (_NEGATED.search(sentence)
                and (wanted[0] in sentence.replace(" ", "") or _REFERENCE.search(sentence))):
            return None
        if not (_RAIN.search(sentence) or wanted[1] in sentence):
            continue
        publisher, statement = _local_source(sentence, source)
        if source and publisher and publisher != source:
            return None
        observed = _rain_notice(statement)
        if not observed:
            return None  # An omitted subject or a joint action may still apply.
        if observed[0] == wanted[0]:
            if observed[1] == wanted[1]:
                return None
            competing = True
        elif observed[0] in wanted[0] or wanted[0] in observed[0]:
            return None
    return "activity_topic_mismatch" if competing else None


def activity_conflict(query: str, body: str) -> str | None:
    """Withhold a competing quotation without deciding the truth of the requested fact."""
    if len(query) > 240 or len(body) > 64_000:
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (not (QUOTE.search(query) or EVENT_COPY.search(query))
            or _MULTIPLE.search(query) or _NEGATED.search(query) or _COMPARISON.search(query)
            or _THIS_WEEK.search(query) or EVENT_CHECK.search(query) and not _WHEN.search(query)):
        return None
    body = unicodedata.normalize("NFC", body)
    source, query = _request_source(query, body)
    claim = event_quote_claim(query)
    if not claim and (not QUOTE.search(query) or not re.fullmatch(r"[가-힣 .?!。！？]+", query)):
        return None
    fields = [cue for cue in (_TIME, _PLACE, _SUPPLIES) if cue.search(query)]
    if "요일" in query and "언제" in query and _TIME not in fields:
        fields.append(_TIME)
    if (_MEET.search(query) or "요일" in query and "어디" in query) and _PLACE not in fields:
        fields.append(_PLACE)
    if not claim and len(fields) != 1:
        return None
    if (re.search(r"[|\x00\[\]<>\x60]|^ {0,3}~{3}|^(?: {4}|\t)", body, re.M)
            or conflicting_publisher(body, source)):
        return None
    body = re.sub(r"[ \t]+", " ", body)
    if claim and _RAIN.search(claim):
        return _rain_mismatch(claim, body, source)
    if _UNCERTAIN.search(query) or _UNCERTAIN.search(body):
        return None
    if claim:
        if query.count("요일") > 1 or _EARLIER.search(query) or _EARLIER.search(body):
            return None
        return _declared_conflict(claim, body, source)
    field = fields[0]
    if (_COMPARISON.search(body) or _THIS_WEEK.search(body)
            or sum(bool(field.search(part)) for part in _STATEMENTS.split(query)) > 1):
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


_DEADLINE_DISPUTED = re.compile(
    r"확인|검증|비판|반[례론박]|부정|정정|수정|바로잡|틀[린렸]|잘못|변경|바뀌|취소|연기|중단|"
    r"미정|미확정|미확인|추후|예외|예시|만약|여부|맞는지|사실인지|비교|대조|또는|각각|"
    r"몇\s*시|언제|누구|어디|연장|조기|선착순|작년|지난해|이전|종전|과거|"
    r"다만|단[ ,，]|보호자|제외|오기|참고|기한"
)
_DEADLINE_GLOBAL_RETRACT = re.compile(r"거짓|오해|오보|사실이\s*아니|사실과\s*다르")
_DEADLINE_CLAUSE_COND = re.compile(
    r"단[ ,，]|다만|경우에|한해|제외|말고|빼고|아니라|아님|없|않|(?<!\w)안(?:\s+|(?=[됩된돼되됨됐될받하해합한할함했열끝닫]))|지만|으나|는데|선착순|연장|조기|기한"
)
_DEADLINE_QUOTE_MARK = re.compile(r"[‘’“”\"'〈〉《》「」『』]")
_DEADLINE_PAREN_SPAN = re.compile(r"\([^()]{1,400}\)")
_DEADLINE_PAREN_KW = re.compile(
    r"마감|연장|조기|변경|예외|경우|선착순|기준|기한|단[ ,，]|다만|"
    r"요일|동절기|하절기|성수기|비수기|시즌|회차|\d+\s*월|\d+\s*일|\d+\s*차|기간"
)
_DEADLINE_SOURCE_LEAD = re.compile(r"^(?:[가-힣]{1,20} ){0,3}(?:자료|공지|안내|게시글|누리집)(?:에서|에는|에)?\s+")
_DEADLINE_ORG_TOKEN = re.compile(
    r"[가-힣]{2,20}(?:생태원|공예원|도서관|박물관|미술관|출판사?|문고|책방|기록관|정원|센터|과학관|습지관|천문대|극단|영화마당|별관|공방)"
)
_DEADLINE_FOLLOWUP_START = re.compile(r"^(?:단[ ,，]|다만|하지만|그러나|※|[-*]\s|\(|위\s|이는\s|단서)")
_DEADLINE_CHANGE_OTHER = re.compile(
    r"기한|연장|변경|정정|조기|취소|예외|다만|단[ ,，]|앞당|늦추|늦춥|늦췄|늘리|늘렸|늘린|늘립|미루|미룹|미뤘|"
    r"무효|폐기|적용되지\s*않|적용\s*안\s*(?:됩|된|돼|되|됨|될|됐|함|합|하|해)|(?<!\w)안\s*(?:끝|닫)|유효하지\s*않|효력이?\s*없|더\s*이상\s*적용"
)
_DEADLINE_VALUE = rf"(?:(?P<month>[0-9]{{1,2}})월\s*(?P<day>[0-9]{{1,2}})일\s+)?(?P<clock>{_CLOCK.pattern})"
_DEADLINE_QUERY_RE = re.compile(
    r"(?:^|\s)(?P<event>[가-힣0-9 ]{2,40}?)\s+마감(?:이|은|을|에| *시각이| *시간이)?\s+"
    + _DEADLINE_VALUE
)
_DEADLINE_BODY_RE = re.compile(
    r"(?:^|[\s,])(?P<event>[가-힣0-9 ]{2,40}?)(?:은|는|이|가)\s+"
    + _DEADLINE_VALUE + r"에?\s+마감(?:합니다|한다|된다|돼요|됩니다|해요|함)?(?=$|[\s.!?。！？])"
)
_DEADLINE_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n+")


def _is_org_name(token: str) -> bool:
    facility = _FACILITY.fullmatch(token)
    return bool(_SOURCE.fullmatch(token) or _PUBLIC_BODY.fullmatch(token)
                or (facility and facility[1] == token) or _DEADLINE_ORG_TOKEN.fullmatch(token))


_LABEL_DEADLINE_KIND = r"(?:입장|발권|접수|신청|예매|매표|관람|등록|제출)"
_NAMED_DEADLINE = re.compile(
    rf"(?P<event>[가-힣0-9 ]{{2,36}} {_LABEL_DEADLINE_KIND}) *마감(?: *시[각간])?"
    rf"(?:[은는이가] | *[:：] *){_DEADLINE_VALUE}(?:입니다|이다)?"
)
_LABEL_DEADLINE_QUERY_RE = re.compile(rf"^(?:(?P<pub>\S+)\s+)?(?P<kind>{_LABEL_DEADLINE_KIND})$")
# Disjoint horizontal-whitespace branches prevent quadratic backtracking on long whitespace before non-clock text.
_LABEL_DEADLINE_BODY_RE = re.compile(
    rf"(?<!\w)(?P<kind>{_LABEL_DEADLINE_KIND})마감(?:[ \t]*[:：][ \t]*|[ \t]+)(?P<clock>{_CLOCK.pattern})|"
    rf"(?<!\w)(?P<kind_ws>{_LABEL_DEADLINE_KIND})[ \t]+마감(?:[ \t]*[:：][ \t]*|[ \t]+)(?P<clock_ws>{_CLOCK.pattern})"
)
_LABEL_QUALIFIER_RE = re.compile(
    r"[월화수목금토일]요일|동절기|하절기|성수기|비수기|시즌|회차|\d+\s*월|\d+\s*일|\d+\s*차|기간"
)
_LABEL_ABSTAIN = object()
_FACILITY_OR_PUB_RE = re.compile(
    r"[가-힣]{2,20}(?:생태원|공예원|도서관|박물관|미술관|출판사?|문고|책방|기록관|정원|센터|과학관|습지관|천문대|극단|영화마당|별관|공방|교육원|문화원|학교)"
)


def _outermost_paren_spans(text: str) -> list[tuple[int, int]] | None:
    """Return balanced outermost paren spans; return None if parentheses are unbalanced."""
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    for idx, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == ")":
            if depth == 0:
                return None
            depth -= 1
            if depth == 0:
                spans.append((start, idx + 1))
                start = -1
    return None if depth != 0 else spans


def _heading_above_text(text: str, pos: int) -> str:
    for line in reversed(text[:pos].splitlines()):
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            return s
        return ""
    return ""


_LABEL_BULLET_PREFIX_RE = re.compile(r"(?:[-*+•·▶▷※]|\d{1,3}[.)]|\(\d{1,3}\)|[가-하][.)])?")


def _label_deadline_conflict(raw_event, expected_pub, wanted_date, wanted_minutes, prose_body, body_nfc, blocks):
    """Detect unambiguous single-occurrence label-style deadlines (e.g. '- 발권 마감: 16:30')."""
    if wanted_date is not None:
        return None
    qm = _LABEL_DEADLINE_QUERY_RE.fullmatch(raw_event)
    if not qm:
        return None
    pub = qm["pub"]
    if pub and (not _is_org_name(pub) or pub not in body_nfc or conflicting_publisher(body_nfc, pub)):
        return _LABEL_ABSTAIN
    if expected_pub and pub and expected_pub != pub:
        return _LABEL_ABSTAIN
    kind = qm["kind"]
    # Count both label-style ("발권 마감") and narrative-style ("발권은 ... 마감") mentions for this kind.
    # Use a lookahead so greedy matching cannot swallow a second mention on the same line.
    all_label_mentions = re.findall(rf"(?<!\w){kind}[ \t]*마감", prose_body)
    all_narrative_mentions = re.findall(rf"(?<!\w){kind}(?=(?:은|는|이|가)?[^\n.。]{{0,120}}?마감)", prose_body)
    if not all_label_mentions:
        return None
    if len(all_label_mentions) != 1 or len(all_narrative_mentions) != 1:
        return _LABEL_ABSTAIN
    label_hits = [
        h for h in _LABEL_DEADLINE_BODY_RE.finditer(prose_body)
        if (h["kind"] or h["kind_ws"]) == kind
    ]
    if len(label_hits) != 1:
        return _LABEL_ABSTAIN
    hit = label_hits[0]
    clock_str = hit["clock"] or hit["clock_ws"]
    clock_span = hit.span("clock") if hit["clock"] is not None else hit.span("clock_ws")
    line_start = prose_body.rfind("\n", 0, hit.start()) + 1
    line_end = prose_body.find("\n", hit.end())
    if line_end == -1:
        line_end = len(prose_body)
    line = prose_body[line_start:line_end]
    # Reject inline quotes, inline code, pipe table rows, and preceding qualifiers (e.g. 단체/사전/야간/1차).
    if ("|" in line or "`" in line or _DEADLINE_QUOTE_MARK.search(line)
            or "?" in line or "？" in line):
        return _LABEL_ABSTAIN
    before_kind = prose_body[line_start:hit.start()].rstrip(" \t")
    before_stripped = before_kind.strip()
    if before_stripped and not (
        _LABEL_BULLET_PREFIX_RE.fullmatch(before_stripped)
        or before_stripped.endswith("(")
        or re.fullmatch(r"(?:<[a-zA-Z][a-zA-Z0-9]*>)+", before_stripped)
    ):
        return _LABEL_ABSTAIN
    # Check heading above, current line, and +/-40-char vicinity for weekday/season/date/period qualifiers.
    head_above = _heading_above_text(prose_body, hit.start())
    prev_nl = prose_body.rfind("\n", 0, max(0, line_start - 1)) + 1
    prev_line = prose_body[prev_nl:max(0, line_start - 1)] if line_start > 0 else ""
    vicinity = prose_body[max(line_start, hit.start() - 40):min(line_end, hit.end() + 40)]
    if (_DAY_GROUP.search(vicinity)
            or _DAY_GROUP.search(head_above)
            or _DAY_GROUP.search(prev_line)
            or _LABEL_QUALIFIER_RE.search(line)
            or _LABEL_QUALIFIER_RE.search(head_above)
            or _LABEL_QUALIFIER_RE.search(prev_line)
            or _DEADLINE_DISPUTED.search(line)
            or _DEADLINE_CHANGE_OTHER.search(line)
            or _DEADLINE_CLAUSE_COND.search(vicinity)):
        return _LABEL_ABSTAIN
    # Reject other clock occurrences matching the requested time anywhere in prose.
    for clock_m in _CLOCK.finditer(prose_body):
        if clock_m.span() == clock_span:
            continue
        try:
            other_min = _minutes(clock_m.group())
        except (ValueError, KeyError):
            return _LABEL_ABSTAIN
        if not wanted_minutes.isdisjoint(other_min):
            return _LABEL_ABSTAIN
    for idx, block in enumerate(blocks):
        if hit.group(0) not in block:
            if _DEADLINE_CHANGE_OTHER.search(block) or (
                len(block) <= 600 and _DEADLINE_FOLLOWUP_START.match(block.lstrip())
            ):
                return _LABEL_ABSTAIN
            if expected_pub:
                for org in (*_DEADLINE_ORG_TOKEN.findall(block), *_FACILITY_OR_PUB_RE.findall(block)):
                    if org != expected_pub:
                        return _LABEL_ABSTAIN
            continue
        if expected_pub:
            for org in (*_DEADLINE_ORG_TOKEN.findall(block), *_FACILITY_OR_PUB_RE.findall(block)):
                if org != expected_pub:
                    return _LABEL_ABSTAIN
        if (_DEADLINE_DISPUTED.search(block) or _DEADLINE_CHANGE_OTHER.search(block)
                or _DAY_GROUP.search(block) or _LABEL_QUALIFIER_RE.search(block)):
            return _LABEL_ABSTAIN
        paren_spans = _outermost_paren_spans(block)
        if paren_spans is None:
            return _LABEL_ABSTAIN
        for p_start, p_end in paren_spans:
            outer = block[p_start:p_end]
            inner = outer[1:-1].strip()
            if inner == hit.group(0).strip():
                continue
            if _DEADLINE_PAREN_KW.search(outer) or _CLOCK.search(outer):
                return _LABEL_ABSTAIN
        if idx + 1 < len(blocks):
            nxt = blocks[idx + 1].lstrip()
            if (_DEADLINE_FOLLOWUP_START.match(nxt)
                    or (_DEADLINE_CHANGE_OTHER.search(nxt) and len(nxt) <= 200)):
                return _LABEL_ABSTAIN
    try:
        obs_minutes = _minutes(clock_str)
    except (ValueError, KeyError):
        return _LABEL_ABSTAIN
    if wanted_minutes.isdisjoint(obs_minutes):
        return "activity_time_mismatch"
    return _LABEL_ABSTAIN


def _separate_deadline(wanted, observed):
    """A repeated clock on a fully named second class is not a second reading."""
    kind = re.search(_LABEL_DEADLINE_KIND + "$", wanted)
    if not kind or not observed.endswith(kind[0]):
        return False
    return _distinct_activities(
        _COMPACT_ACTIVITY.fullmatch(wanted.removesuffix(kind[0])),
        _COMPACT_ACTIVITY.fullmatch(observed.removesuffix(kind[0])),
        wanted, observed,
    )


def deadline_time_conflict(query: str, body: str, *, markdown: bool = True) -> str | None:
    """Detect direct clock-time mismatch for a single explicit Korean deadline request."""
    if len(query) > 240 or len(body) > 64_000:
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if "마감" not in query:
        return None
    claim = event_quote_claim(query)
    if (EVENT_CHECK.search(query) or not claim and (_STATEMENTS.search(query) or re.search(r"[?？]", query))
            or not (QUOTE.search(query) or EVENT_COPY.search(query))
            or _DEADLINE_DISPUTED.search(query) or _DEADLINE_CLAUSE_COND.search(query)):
        return None
    if len(list(_CLOCK.finditer(query))) != 1:
        return None
    q_match = _DEADLINE_QUERY_RE.search(query) or _DEADLINE_BODY_RE.fullmatch(claim or "")
    if not q_match:
        return None
    raw_event = q_match["event"].strip()
    source_lead = _DEADLINE_SOURCE_LEAD.match(raw_event)
    publisher = None
    if source_lead:
        publisher = re.sub(r"(?:자료|공지|안내|게시글|누리집)(?:에서|에는|에)?\s*$", "", source_lead[0]).strip()
        raw_event = raw_event[source_lead.end():].strip()
    if len(raw_event) < 2:
        return None
    wanted_date = (int(q_match["month"]), int(q_match["day"])) if q_match["month"] and q_match["day"] else None
    try:
        wanted_minutes = _minutes(q_match["clock"])
    except (ValueError, KeyError):
        return None
    body_nfc = unicodedata.normalize("NFC", body)
    if "마감" not in body_nfc:
        return None
    if publisher and (publisher not in body_nfc or conflicting_publisher(body_nfc, publisher)):
        return None
    if _DEADLINE_GLOBAL_RETRACT.search(body_nfc):
        return None
    prose_body, dropped_lines = split_fenced_and_blockquotes(body_nfc, markdown=markdown)
    for dline in dropped_lines:
        d_stripped = dline.strip()
        if not d_stripped:
            continue
        if (_DEADLINE_CHANGE_OTHER.search(d_stripped)
                or _DEADLINE_DISPUTED.search(d_stripped)
                or _DEADLINE_FOLLOWUP_START.match(d_stripped)):
            return None
        for clock_m in _CLOCK.finditer(d_stripped):
            try:
                other_min = _minutes(clock_m.group())
            except (ValueError, KeyError):
                return None
            if not wanted_minutes.isdisjoint(other_min):
                return None
    q_compact = "".join(raw_event.split())
    lead_pub, _, lead_rest = raw_event.partition(" ")
    lead_is_org = bool(lead_rest and _is_org_name(lead_pub))
    lead_rest_compact = "".join(lead_rest.split()) if lead_is_org else ""
    expected_pub = publisher or (lead_pub if lead_is_org else "")
    for line in prose_body.splitlines():
        if line.lstrip().startswith("#"):
            if _DEADLINE_DISPUTED.search(line):
                return None
            if ((group := _GROUP.search(line)) and group[1] not in q_compact
                    or (weekday := _WEEKDAY.search(line)) and weekday[1] not in q_compact
                    or (period := _DAY_GROUP.search(line)) and period[0] not in q_compact):
                return None
            if expected_pub:
                for org in _DEADLINE_ORG_TOKEN.findall(line):
                    if org != expected_pub:
                        return None
    blocks = [b for b in _DEADLINE_PARAGRAPH_SPLIT.split(prose_body) if b.strip()]
    label_conflict = _label_deadline_conflict(
        raw_event, expected_pub, wanted_date, wanted_minutes, prose_body, body_nfc, blocks
    )
    if label_conflict is _LABEL_ABSTAIN:
        return None
    if label_conflict:
        return label_conflict
    matched_disjoint = False
    matched_any = False
    matched_indices: list[int] = []
    for idx, block in enumerate(blocks):
        if "마감" not in block:
            if _DEADLINE_CHANGE_OTHER.search(block) or (
                len(block) <= 600 and _DEADLINE_FOLLOWUP_START.match(block.lstrip())
            ):
                return None
            for clock_m in _CLOCK.finditer(block):
                try:
                    other_min = _minutes(clock_m.group())
                except (ValueError, KeyError):
                    return None
                if not wanted_minutes.isdisjoint(other_min):
                    return None
            continue
        if (_DEADLINE_DISPUTED.search(block)
                or _DEADLINE_CHANGE_OTHER.search(block)
                or any(_DEADLINE_PAREN_KW.search(m.group()) or _CLOCK.search(m.group())
                       for m in _DEADLINE_PAREN_SPAN.finditer(block))):
            return None
        if expected_pub:
            for org in _DEADLINE_ORG_TOKEN.findall(block):
                if org != expected_pub:
                    return None
        for sentence in prose(block):
            if "마감" not in sentence:
                if _DEADLINE_CHANGE_OTHER.search(sentence) or _DEADLINE_FOLLOWUP_START.match(sentence.lstrip()):
                    return None
                for clock_m in _CLOCK.finditer(sentence):
                    try:
                        other_min = _minutes(clock_m.group())
                    except (ValueError, KeyError):
                        return None
                    if not wanted_minutes.isdisjoint(other_min):
                        return None
                continue
            if len(sentence) > 300 or "?" in sentence or "？" in sentence:
                return None
            if _DEADLINE_CLAUSE_COND.search(sentence) or _DEADLINE_QUOTE_MARK.search(sentence):
                return None
            b_matches = list(_DEADLINE_BODY_RE.finditer(sentence))
            if not b_matches and (label := _NAMED_DEADLINE.fullmatch(sentence)):
                b_matches.append(label)
            if not b_matches:
                obs_compact = "".join(sentence.split())
                if q_compact in obs_compact or (lead_rest_compact and lead_rest_compact in obs_compact):
                    return None
                for clock_m in _CLOCK.finditer(sentence):
                    try:
                        other_min = _minutes(clock_m.group())
                    except (ValueError, KeyError):
                        return None
                    if not wanted_minutes.isdisjoint(other_min):
                        return None
                continue
            if len(b_matches) != 1 or len(list(_CLOCK.finditer(sentence))) != 1:
                return None
            bm = b_matches[0]
            if not _LABEL_BULLET_PREFIX_RE.fullmatch(sentence[:bm.start("event")].strip()):
                return None  # Do not ignore a qualifier before a comma or colon.
            obs_compact = "".join(bm["event"].split())
            exact_event = obs_compact == q_compact
            if not exact_event and lead_rest_compact and obs_compact == lead_rest_compact:
                if lead_pub in body_nfc and not conflicting_publisher(body_nfc, lead_pub):
                    exact_event = True
            if not exact_event:
                # A shorter title may still mean the same event. Only disregard
                # a shared clock when it is attached to a distinct named class.
                target_cmp = lead_rest_compact or q_compact
                if obs_compact in q_compact or q_compact in obs_compact or obs_compact in target_cmp or target_cmp in obs_compact:
                    return None
                if (bm.span() == (0, len(sentence)) and not _MULTIPLE.search(sentence)
                        and _separate_deadline(target_cmp, obs_compact)):
                    continue
                try:
                    other_min = _minutes(bm["clock"])
                except (ValueError, KeyError):
                    return None
                if not wanted_minutes.isdisjoint(other_min):
                    return None
                continue
            if wanted_date:
                if not (bm["month"] and bm["day"]) or wanted_date != (int(bm["month"]), int(bm["day"])):
                    return None
            try:
                obs_minutes = _minutes(bm["clock"])
            except (ValueError, KeyError):
                return None
            matched_any = True
            matched_indices.append(idx)
            if wanted_minutes.isdisjoint(obs_minutes):
                matched_disjoint = True
            else:
                return None
    if matched_any and matched_disjoint:
        for idx in matched_indices:
            if idx + 1 < len(blocks):
                nxt = blocks[idx + 1].lstrip()
                if (_DEADLINE_FOLLOWUP_START.match(nxt)
                        or (_DEADLINE_CHANGE_OTHER.search(nxt) and len(nxt) <= 200)):
                    return None
        return "activity_time_mismatch"
    return None
