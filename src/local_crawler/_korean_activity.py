"""Explicitly conflicting subjects in short Korean activity notices."""

import re
import unicodedata

from ._korean_institution import _SOURCE, conflicting_publisher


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
    r"(?<!\w)(?:(?:오[전후]|저녁|아침|밤|낮) *(?:0?[1-9]|1[0-2])|[01]?[0-9]|2[0-3])"
    r"(?::[0-5][0-9](?![0-9])|시(?!간)(?: *[0-5]?[0-9]분)?(?! *[0-9]))"
)
_TIME_FIELD = r"(?:(?:시작|운영|종료|진행|이용|관람|개장|개관) *)?시(?:간표?|각)"
_TIME = re.compile(_TIME_FIELD + r"|몇 *시(?!간)")
_WEEKDAY = re.compile(r"(?<!\S)(?:매주 *)?([월화수목금토일]요일)(?:에는?|마다|은|의)?(?= |$)")
_SCHEDULE = re.compile(r"요일|[0-9] *[:시]|오[전후]|시각|시간")
_DAY_GROUP = re.compile(r"평일|주중|주말|공휴일|매일|다른 *날|[월화수목금토일] *[,·ㆍ/~∼～–—-]|\([월화수목금토일]\)")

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
    source = _SOURCE.fullmatch(first)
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
    event = re.sub(r"[은는의]$", "", _WEEKDAY.sub("", prefix).strip())
    if re.fullmatch(r"[가-힣]{2,20}(?: [가-힣]{1,20}){0,3}", event):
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
    if _MEET.search(query) and _PLACE not in fields:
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
    statement = _one_statement(body, _SCHEDULE if field is _TIME else field)
    if not statement:
        return None
    _, statement = _without_source(statement)
    if field is _TIME:
        return _weekday_conflict(query, body, statement)
    return _topic_conflict(query, body, statement, field)
