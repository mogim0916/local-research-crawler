"""Explicitly conflicting subjects in short Korean activity notices."""

import re
import unicodedata

from ._korean_institution import _PUBLIC_BODY, _SOURCE, conflicting_publisher


_STATEMENTS = re.compile(r"[\r\n]|(?<=[.!?。！？])\s+")
_QUOTE = re.compile(r"인용|발췌|그대로|원문(?:으로|에서|을 (?:보여|옮겨|읽어))")
_MULTIPLE = re.compile(
    r"구별|차이|다른|달리|여러|각각|모두|또는|그리고| 및 |[과와] |부터|까지|관련|대신|말고|빼고"
)
_UNCERTAIN = re.compile(
    r"비교|대조|정정|수정|변경|취소|연기|중단|휴[관무점장]|제외|예외|미정|미확정|추후|오류|오타|틀린|틀렸|잘못|불일치|무효|예시"
    r"|[0-9] *(?:년|월|일)|[0-9]{1,4}[./-][0-9]|이번 *주|다음 *주|지난 *주"
)
_NEGATED = re.compile(r"아니|아닌|아님|아닙|않|없|불가|미제공|(?<!\w)(?:안|못)(?!\w)")
_REFERENCE = re.compile(r"(?:이|그|위|앞|기존|해당) *(?:내용|설명|공지|안내|문구|정보|일정)")
_CLOCK = re.compile(
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *)?(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉|열[한두]?)"
    r" *시(?: *반)?(?=에|부터|까지|입|이|[ .。!]|$)|"
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *(?:0?[1-9]|1[0-2])|[01]?[0-9]|2[0-3])"
    r"(?::[0-5][0-9](?![0-9])|시(?!간)(?: *[0-5]?[0-9]분)?(?! *[0-9]))"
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

_ACTIVITY = re.compile(
    r"([가-힣]{2,20}) (교실|산책|수업|모임|체험|탐방|강좌|강연|워크숍|실습|기행|투어)(?:의|[은는]|에(?:서)?는?)? "
)
_GENERIC = frozenset(
    "어린이 유아 가족 청소년 성인 일반 초등 학생 주말 평일 야간 특별 정규 체험 문화 교육 전통 프로그램".split()
)
_PLACE = re.compile(r"(?:(?:집결|집합|모임|모이는|만나는) *(?:장소|곳)|장소)")
_MEET = re.compile(r"어디(?:에서|서|에)? (?:모이|만나|집결|집합)")
_SUPPLIES = re.compile(r"(?:(?:필요한|챙길|가져갈|지참할|개인) )?(?:준비물|지참물|준비 *물품)")


def _without_source(text):
    first, _, rest = text.partition(" ")
    source = _SOURCE.fullmatch(first) or _PUBLIC_BODY.fullmatch(first)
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
    query = re.sub(r"^(?:[가-힣]{1,20} ){0,3}자료에서 ", "", query)
    cue = _WHEN.search(query) if field is _TIME else re.search(r"어디|장소", query)
    if not cue or not (requested := _scheduled_subject(query[:cue.start()])):
        return None
    day, event = requested
    if field is _PLACE:
        return _exclusive_venue(day, event, body)
    sentence = _one_statement(body, _CLOCK)
    if not sentence or _DAY_GROUP.search(body) or body.count(day) != 1:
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


def _topic_conflict(query, body, statement, field):
    requested, observed = _ACTIVITY.match(query), _ACTIVITY.match(statement)
    if (not requested or not observed or requested[2] != observed[2]
            or requested[1] in _GENERIC or observed[1] in _GENERIC
            or "요일" in query or "요일" in body or body.count(requested[2]) != 1):
        return None
    # A longer title or a shared stem may designate the same class.
    topic = requested[1]
    if (topic in "".join(body.split()) or observed[1] in query
            or any(topic[i:i + 2] in observed[1] for i in range(len(topic) - 1))):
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


def activity_conflict(query: str, body: str) -> str | None:
    """Only a single quotation target and an explicit competing assertion qualify."""
    if len(query) > 240 or len(body) > 64_000:
        return None
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if (not _QUOTE.search(query) or not re.fullmatch(r"[가-힣 .?!。！？]+", query)
            or _MULTIPLE.search(query) or _NEGATED.search(query) or _UNCERTAIN.search(query)):
        return None
    source, query = _without_source(query)
    fields = [cue for cue in (_TIME, _PLACE, _SUPPLIES) if cue.search(query)]
    if "요일" in query and "언제" in query and _TIME not in fields:
        fields.append(_TIME)
    if (_MEET.search(query) or "요일" in query and "어디" in query) and _PLACE not in fields:
        fields.append(_PLACE)
    if len(fields) != 1:
        return None
    field = fields[0]
    if sum(bool(field.search(part)) for part in _STATEMENTS.split(query)) > 1:
        return None
    body = re.sub(r"[ \t]+", " ", unicodedata.normalize("NFC", body))
    if (_UNCERTAIN.search(body) or re.search(r"[|\x00\[\]<>\x60]", body)
            or conflicting_publisher(body, source)):
        return None
    if conflict := _notice_conflict(query, body, field):
        return conflict
    statement = _one_statement(body, _SCHEDULE if field is _TIME else field)
    if not statement:
        return None
    _, statement = _without_source(statement)
    if field is _TIME:
        return _weekday_conflict(query, body, statement) if _TIME.search(query) else None
    return _topic_conflict(query, body, statement, field)
