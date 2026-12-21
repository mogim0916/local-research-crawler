"""Keep a lexical hit on a Korean quantity tied to the row that states it."""

from hashlib import sha256
import re
from typing import NamedTuple
from unicodedata import normalize

from ._korean_claim import EVENT_CHECK, QUOTE, _OPEN
from ._korean_institution import _CAUTION, conflicting_publisher
from ._korean_table_layout import INDEX_LABEL, compact_measurement, long_reference, physical_record, record_grid
from ._korean_year_table import (
    _CONDITIONAL, _DECLARED_STATUS, _DISPUTE, _FIELD, _ITEM, _MEASURE, _NUMBER, _ROW, _STATUS, _TABLE, _VALUE,
    _WIDE_ALT_DEC_RE, _WIDE_ALT_VAL_RE, _WIDE_SUMMARY_HEAD_RE, _YEAR_CELL, _YEAR_HEADER, _decimal,
    _iter_plain_tables, _measure,
    _norm_ws, _unit_key, TableEvidence,
)


# A package does not specify the number of individual objects in it.
_PACKAGES = frozenset({"상자", "박스", "묶음", "포대", "봉지", "세트", "팩"})
_INDIVIDUAL = frozenset({"장", "권", "개", "점", "부"})
_BOUND = re.compile(r" *(이상|이하|미만|초과)$")
_INTERVAL = rf"(?:{_NUMBER} *(?:{_MEASURE})? *(?:\\?~|∼|～|–|-) *)?"
_FIGURE = re.compile(
    rf"(?<![\w.,+−±~-])(?P<start>{_INTERVAL})(?P<margin>± *)?(?P<number>{_NUMBER}) *(?P<unit>{_MEASURE}?)"
    r"(?: *(?P<bound>이상|이하|초과|미만))?"
    r"(?:(?P<plain>이?다|입니다|(?:이었|였)(?:다|습니다))|(?:이?라|(?:이었|였)다)[는고]|인|이?면|으?로"
    r"""|(?P<literal>(?=[.。]?(?:[’”'"»」』》〉]|$)))"""
    r"|[을를]? +(?P<action>(?:기증)?받았|[가-힣]{2,12}했)다[는고])"
    r"(?!\w)"
)
_CELL = re.compile(rf"(?P<start>{_INTERVAL})(?P<margin>± *)?{_VALUE.pattern}")
_RECEIVED = re.compile(r"입수|수령|기증|접수|수집")
_YEAR_FIELD = re.compile(r"((?:19|20)\d{2})(?: *년도?)?(?: *\( *(" + _MEASURE + r") *\))?")
_SOURCE = re.compile(
    r"^(?P<name>[가-힣]{2,30}(?:관|원|센터|학교|재단|자료실|도서실|공사|공단|공방|농장|연구소))"
    r"(?:의|에서(?:는)?|이|가|(?= +(?:표|자료|통계|보고서|실적표|집계표))) +"
)
_CONTEXT_CHANGE = re.compile(r"정정|바로잡|수정|번복|오류|오기|무효|철회|폐기|보류|미확정|잠정|취소")
_UNIT_LABEL = re.compile(rf"(?i:단위|units?) *[:：] *({_MEASURE})(?= *[)\]】]|$)")
_CAPTION_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2}) *년도?")
_GENERIC = re.compile(r"수량|인원|실적|결과|값|수치|건수|금액")
_SCOPE = re.compile(r"비고|조건|구분|분기|반기|세대|구간|기간|분류|등급|성별|연령대|자료명?|대상|지역|유형|단계")
_MARKS = re.compile(r"""[‘’“”'"«»「」『』《》〈〉]""")
_QUOTED_YEAR = re.compile(r"""[‘“«「『《〈"'](?= *(?:19|20)\d{2} *년)""")
_SUPPORT = re.compile(r"근거|입증|증거|뒷받침|지지|원문|일치하는|사실이라고|맞다고 *확인|인용|발췌|옮겨 *적")
_ONLY_SUPPORT = re.compile(r"입증|뒷받침|지지[하할]|근거만|증거만|일치하는|사실이라고 *쓴 *곳만|맞다고 *확인한")
_REBUT = re.compile(r"반박|반증|반대되|바로잡|틀렸|잘못(?:됐|되|된)|어긋나|뒤집|사실과 *다[를른]|오류|거짓|정정할")
COMPARE_RECORD = re.compile(r"(?:자료|원문|본문|보고서|통계|기록|표)[과와] *(?:비교|대조)")
_CHECK = re.compile(
    r"맞(?:는지|나[요]?|아[요]?|든)|사실(?:인지|일까|인가)|판단할 *자료|검토|일치합니까|"
    r"맞춰 *보|여부|확인을 *부탁|불확실|미확인|미정|아직|원문은? *뭐라고|"
    r"어떻게|살펴보|검증|진위|사실이야|맞습니까|맞을까"
)
_ASK_UNIT = re.compile(
    rf"(?<!\w)(?:몇 *(?P<unit>{_MEASURE}?)"
    r"(?:인가요?|이야|야|입니까|인지|이죠|죠|예요|이에요)?"
    rf"|(?P<scale>{_MEASURE}) *단위(?:로)?|얼마(?:인지|야|인가요?|입니까)?)"
    r"(?=$|[\s?.!？])"
)
_ASK_RECORD = re.compile(
    r"(?<=[가-힣])(?:은|는|을|를)? *(?:몇 *명|얼마|알려|보여|인용|발췌|찾아|[?？])"
)
_METRIC_END = re.compile(r"(?:금액|인원|누계|합계|수치|수량|실적|비율|인원수|건수|요금|[가-힣]량| 수)$")
_AGGREGATE = re.compile(r"(?<!\w)(?:연간 *)?(?:누계|합계|총계|누적)(?:[은는이가을를의])?(?!\w)")
_REPORT_LABEL = re.compile(r"(?:^| +)(?:(?:연간|연도별|부문별|항목별) *)?(?:기록|결과|실적|통계|집계|현황|보고서)$")
_DIMENSION = re.compile(
    r" +(?:부문|항목|구분|분야|분류|대상|종목|유형)(?:에서(?:는)?|[은는이가을를의에]|중)(?!\w)"
)
_PART_YEAR = re.compile(r"[상하] *반기|[1-4] *분기|(?:1[012]|[1-9]) *월|월간|월평균|분기별|일평균|하루|한 *달")
_QUANTITY_PERIOD = re.compile(r"(?<!\d)(?:제 *)?([상하] *반기|[1-4] *분기)(?:에는?|의|은)?")
_ANNUAL = re.compile(r"(?<!\w)(?:연간|연도별)(?!\w)")
_UNAVAILABLE = re.compile(r"미(?:집계|정|상|공개|산정|확정|발표)|집계 *전|자료 *없음|확인 *불가")
_FOOTNOTE = re.compile(r"[※†‡]$")
_NOTE_LABEL = re.compile(
    rf"(?<!\w)([가-힣]{{1,24}}?(?: +수)?)(?: *\( *({_MEASURE}) *\))?"
    r"(?:은|는|이|가|에서|(?= *[:：])|(?= +\d))(?=\W|$)"
)
_BEFORE_VALUE = re.compile(rf"[\s:：]*{_NUMBER}")
_NOTE_YEAR = re.compile(_CAPTION_YEAR.pattern + r"(?:에는|[은는의에])?")
_NOTE_BREAK = re.compile(r"(?<=[.。])\s+|\s+(?=[※†‡])")
_NOTE_MODIFIER = re.compile(
    r"(?<!\w)(?:실제(?:로는?)?|최종|확정|(?:공표|발표|확인|공개|보고|집계|확정|수정|정정)된)(?!\w)"
)
_LABEL_CONDITION = re.compile(
    r"아니|아닌|아님|아닙|않|제외|미(?:집계|공개|확정)|한정|한함|"
    r"\d *(?:이상|이하|미만|초과)|"
    r"(?:량|수치|인원|건수|실적|값|합계|총계|누계)(?:은|는|이|가)? *[:：]? *\d"
)
_EMPHASIS = re.compile(r"(\*\*|__)([^*_<>\[\]\x60\n]+)\1")


class _Claim(NamedTuple):
    subject: str
    year: str | None
    number: str | None
    unit: tuple | None
    bound: str | None
    action: str
    source: str
    status: str | None
    start: str | None
    margin: bool
    direction: str = "support"
    statement: bool = False
    support_only: bool = False


def _unit(text):
    text = text.strip()
    if text in _PACKAGES or text in {"%p", "편", "종", "팀", "통", "구획", "곳", "석", "병", "세"}:
        return text, None
    if measure := _measure(text):
        return _unit_key(measure)


def _range_start(m):
    if m["start"]:
        return _VALUE.fullmatch(m["start"].rstrip(" ~\\∼～–-"))


def _statement_parts(query, amount):
    """An error *count* or an unconfirmed *status* need not be a request to refute."""
    before = query[:amount.start()]
    left = 0
    for separator in re.finditer(r"[.!?。！？:：] *", before):
        left = separator.end()
    if opening := _QUOTED_YEAR.search(before, left):
        left = opening.end()
    return before[left:], query[:left] + " " + query[amount.end():]


def _claim(query, *, table=False):
    """Separate a quoted assertion from its instruction before binding any axes.

    Prose decision checks consume support claims only. The table reader also
    uses the same subject to look up an open question or a contrary figure.
    """
    from .query_intent import _YEAR_LABEL

    if len(query) > 500 or not re.search(r"\d", query) or re.search(r"환산|계산|변환|달라도|상관없이", query):
        return None
    query = _norm_ws(normalize("NFC", query))
    amounts = [m for m in _FIGURE.finditer(query) if m["unit"] != "년"]
    statement = len(amounts) == 1 and (
        amounts[0]["plain"] is not None or amounts[0]["literal"] is not None
        or table and amounts[0][0].endswith("라는")
        and bool(re.match(r" *주장을? +반박(?:하는|할|해|한)", query[amounts[0].end():]))
    )
    direction = "support"
    instruction = ""
    questions = []
    if statement:
        prefix, instruction = _statement_parts(query, amounts[0])
        if _CHECK.search(instruction) or COMPARE_RECORD.search(instruction):
            direction = "check"
        elif _REBUT.search(instruction):
            direction = "refute"
        elif not _SUPPORT.search(instruction):
            return None
        if direction != "support" and not table:
            return None
    elif table and not amounts:
        questions = list(_ASK_UNIT.finditer(query))
        if not questions:
            questions = [m for m in _ASK_RECORD.finditer(query) if _METRIC_END.search(query[:m.start()])]
        if not questions:
            return None
        direction = "open"
    elif (not (QUOTE.search(query) or re.search(r"근거|입증|뒷받침", query))
            or _CAUTION.search(query) or EVENT_CHECK.search(query) or _DISPUTE.search(query) or _OPEN.search(query)):
        return None
    if direction == "open":
        m = questions[-1]
        symbol = (m["unit"] or m["scale"]) if m.re is _ASK_UNIT else None
    elif len(amounts) == 1:
        m, = amounts
        symbol = m["unit"]
    else:
        return None
    unit = _unit(symbol) if symbol else None
    if symbol and not unit:
        return None
    prefix = _MARKS.sub(" ", prefix if statement else query[:m.start()])
    rest = prefix + " " + _MARKS.sub(" ", query[m.end():])
    dates = list(_YEAR_LABEL.finditer(rest))
    if (direction == "open" and not dates) or len(dates) > 1 or re.search(r"\d", re.sub(
            r"(?<!\w)\d{1,3}(?:대|분기|세|인당)(?!\w)", " ", _YEAR_LABEL.sub(" ", rest))):
        return None
    subject = _norm_ws(_YEAR_LABEL.sub(" ", prefix))
    org = _SOURCE.match(subject) if not statement and direction != "open" else None
    if org:
        subject = subject[org.end():]
    subject = re.split(r"(?:^| +)(?:원문 +)?(?:자료|통계|표|실적표|집계표|보고서)에(?:서)? +", subject)[-1]
    statuses = _DECLARED_STATUS.findall(subject)
    if re.match(r" +확정(?:된|됐|되었)", query[m.end():]):
        statuses.append("확정")
    if len(statuses) > 1:
        return None
    subject = _norm_ws(_DECLARED_STATUS.sub(" ", subject))
    if not subject or len(subject) > 120:
        return None
    if direction == "open":
        if re.search(r"비교|차이|대조|각각|모두|이전|이후", query):
            return None
        return _Claim(subject, dates[0]["year"], None, unit, None, "", "",
                      statuses[0] if statuses else None, None, False, "open")
    start = _range_start(m)
    if start and start["unit"] and _unit(start["unit"]) != unit:
        return None
    action = (m["action"] or "").removesuffix("했")
    return _Claim(subject, dates[0]["year"] if dates else None, m["number"], unit, m["bound"],
                  action, org["name"] if org else "", statuses[0] if statuses else None,
                  start["number"] if start else None, bool(m["margin"]), direction, statement,
                  direction == "support" and bool(_ONLY_SUPPORT.search(instruction)))


def _consume_label(text, name):
    from ._preserved_table import _axis_label

    if (not name or len(name) > 80 or not re.fullmatch(r"[\w ]+", name)
            or name.replace(" ", "") not in text.replace(" ", "")):
        return None
    axis = _axis_label(name)
    match = axis.search(text)
    if not match or axis.search(text, match.end()):
        return None
    # "아동 부문에서" and "판화 항목의" still have distinct labels.
    end = match.end()
    if role := _DIMENSION.match(text, end):
        end = role.end()
    return _norm_ws(text[:match.start()] + " " + text[end:])


def _caption_parts(caption):
    text = _CAPTION_YEAR.sub(" ", _UNIT_LABEL.sub(" ", caption))
    return [_norm_ws(s) for s in re.split(r"[·|｜;]| +- +", text)]


def _matches_subject(claim, year_kind, field, labels, caption):
    # Consume complete names, not fragments of a different population. A
    # subject, period or condition left over on either side stays unresolved.
    remaining = claim.subject
    for name in sorted(labels, key=len, reverse=True):
        remaining = _consume_label(remaining, name)
        if remaining is None:
            return False
    if claim.action:
        kind = year_kind or field.removesuffix("수량").removesuffix("량").strip()
        if claim.action.endswith("받았"):
            if not _RECEIVED.fullmatch(kind):
                return False
        elif kind != claim.action:
            return False
        if _GENERIC.fullmatch(field) or field.replace(" ", "") in {kind + "량", kind + "수량"}:
            field = ""
    if field:
        if claim.status and _GENERIC.fullmatch(field) and re.fullmatch(
                r"(?:수량|인원|실적|결과|값|수치|건수|금액)[은는이가]?", remaining):
            return True
        stem = re.fullmatch(r"([가-힣]{2,12}) *(?:횟수|건수|수량)", field)
        if not remaining and stem and any(name.endswith(stem[1]) for name in labels):
            return True
        remaining = _consume_label(remaining, field)
        if remaining is None:
            return False
    if _AGGREGATE.search(caption):
        remaining = _norm_ws(_AGGREGATE.sub(" ", remaining))
    for part in _caption_parts(caption):
        part = _REPORT_LABEL.sub("", _norm_ws(_AGGREGATE.sub(" ", part)))
        if not part:
            continue
        if (rest := _consume_label(remaining, part)) is not None:
            remaining = rest
        elif part.endswith((" 부문", " 대상", " 전용")):
            return False
    return not remaining or bool(field and re.fullmatch(r"(?:값|수치)[이가]?", remaining))


class _Reading(NamedTuple):
    row: list[str]
    result: str | None
    column: int
    dimensions: tuple[int, ...]
    field: str
    heading: tuple[int, int] | None = None
    unit_line: tuple[int, int] | None = None


def _compare(claim, text, units):
    if _UNAVAILABLE.fullmatch(text):
        if claim.unit and any(u and _unit(u) != claim.unit for u in units):
            return "unit"
        return None if claim.direction in {"open", "check"} else "missing"
    mark = _FOOTNOTE.search(text)
    if mark:
        text = text[:-1]
    limit = _BOUND.search(text)
    if (limit[1] if limit else None) != claim.bound:
        return "condition"
    if not (value := _CELL.fullmatch(_BOUND.sub("", text))):
        return "value"
    start = _range_start(value)
    if (bool(start) != bool(claim.start) or bool(value["margin"]) != claim.margin
            or start and _decimal(start["number"]) != _decimal(claim.start)):
        return "condition"
    # A field unit, an explicit unit column and an embedded measure must agree.
    observed = {_unit(u) for u in (*units, value["unit"], start and start["unit"]) if u}
    if len(observed) != 1 or None in observed:
        return "unit"
    actual, = observed
    if claim.unit and actual != claim.unit:
        if (actual[0] in _PACKAGES and claim.unit[0] in _INDIVIDUAL
                or actual[0] in _INDIVIDUAL and claim.unit[0] in _PACKAGES):
            return "packaging"
        return "unit"
    if claim.number is not None and _decimal(value["number"]) != _decimal(claim.number):
        if claim.direction not in {"refute", "check"}:
            return "value"
    elif claim.direction == "refute":
        return "matching_value"
    return "footnote" if mark else None


def _label_text(text):
    """Only unwrap a complete emphasized cell for comparison, never the quoted row."""
    text = normalize("NFC", text)
    if text.startswith(("**", "__")) and (m := _EMPHASIS.fullmatch(text)):
        return m[2].strip()
    return text


def _ambiguous_label(text):
    """Do not silently discard a negation, a period range or a competing figure."""
    text = normalize("NFC", text)
    other = _CAPTION_YEAR.sub(" ", text)
    return bool(re.search(r"\d *년? *(?:\\?~|∼|～|–|-) *\d", text)
                or _LABEL_CONDITION.search(other) or _WIDE_ALT_VAL_RE.search(other)
                or _WIDE_ALT_DEC_RE.search(other)
                or len(re.findall(r"(?i:단위|units?) *[:：]", text)) != len(_UNIT_LABEL.findall(text)))


def _quantity_periods(*contexts, default=frozenset()):
    """A local annual declaration stops inheritance from a partial-period heading."""
    for text in contexts:
        parts = {part.replace(" ", "") for part in _QUANTITY_PERIOD.findall(text)}
        if parts or _ANNUAL.search(text):
            return parts
    return default


def _read_grid(claim, grid, caption="", unit_line="", *, prose=False, periods=frozenset(), headings=()):
    """Resolve a date down a column or across a header, never in both places."""
    header = [_label_text(h) for h in grid[0]]
    rows = grid[1:]
    caption = _label_text(caption)
    unit_line = _norm_ws(unit_line)
    if unit_line and not _UNIT_LABEL.search(unit_line):
        return
    if not rows or len(header) > 32 or len(set(header)) != len(header) or not all(header):
        return
    if prose:
        inherited = _quantity_periods(caption, *headings)
        caption = _QUANTITY_PERIOD.sub(" ", caption)
    if (_ambiguous_label(caption) or _WIDE_SUMMARY_HEAD_RE.search(_AGGREGATE.sub(" ", caption))
            or any(m[0] not in claim.subject for m in _PART_YEAR.finditer(caption))):
        return
    dates = [i for i, h in enumerate(header) if _YEAR_HEADER.fullmatch(h)
             or re.fullmatch(r"[가-힣]{2,12} *연도", h)]
    years = {i: m for i, h in enumerate(header) if (m := _YEAR_FIELD.fullmatch(h))}
    caption_years = set(_CAPTION_YEAR.findall(caption))
    if prose and claim.year and not caption_years:
        caption_years = next((set(y) for h in headings if (y := _CAPTION_YEAR.findall(h))), set())
    if (len(dates) > 1 or (dates and years) or bool(claim.year) != bool(dates or years or caption_years)
            or caption_years and caption_years != {claim.year}):
        return
    if dates and not prose and any(claim.year in r[dates[0]] and not _YEAR_CELL.fullmatch(_label_text(r[dates[0]]))
                                  for r in rows):
        return
    year_kind = ""
    if dates and not _YEAR_HEADER.fullmatch(header[dates[0]]):
        year_kind = header[dates[0]].removesuffix("연도").strip()
    if year_kind and not claim.action:
        return
    unit = header.index("단위") if "단위" in header else None
    # On a horizontal year axis the metric and its unit can be jointly
    # declared in the caption. No value may borrow another column's unit.
    metrics = [m for part in _caption_parts(caption) if years and (m := _FIELD.fullmatch(part))
               and m[2] and _unit(m[2])]
    if len(metrics) > 1:
        return
    labels, values, column_periods = [], {}, {}
    for i, title in enumerate(header):
        if prose and (period := _QUANTITY_PERIOD.match(title) or _ANNUAL.match(title)):
            column_periods[i] = _quantity_periods(period[0])
            title = title[period.end():].strip()
        if INDEX_LABEL.fullmatch(title):
            if any(len(r[i]) > 400 and not long_reference(r[i]) for r in rows):
                return
            continue
        if i in dates or i == unit:
            continue
        if i in years:
            if years[i][1] == claim.year:
                values[i] = (metrics[0][1] if metrics else "", years[i][2])
        elif (_ITEM.fullmatch(title) or _SCOPE.fullmatch(title) or _STATUS.fullmatch(title)
              or not (prose and "(" in title)
              and all(not re.search(r"\d", row[i]) and not _UNAVAILABLE.fullmatch(row[i]) for row in rows)):
            labels.append(i)
        elif named := _FIELD.fullmatch(title):
            values[i] = (named[1], named[2])
    shared_units = _UNIT_LABEL.findall(caption) + _UNIT_LABEL.findall(unit_line)
    shared_units.extend(m[2] for m in metrics)
    if (unit is not None or shared_units) and len(values) != 1:
        return
    for original in rows:
        row = [_label_text(text) for text in original]
        temporal = []
        if prose:
            # A separate period column or a qualified year overrides only
            # its own table. Other dimension labels must still match.
            temporal = [i for i in labels if _QUANTITY_PERIOD.fullmatch(row[i]) or _ANNUAL.fullmatch(row[i])]
            stated = " ".join(row[i] for i in dates + temporal)
            row_period = _quantity_periods(stated, default=None)
            if row_period is not None and row_period != periods:
                continue
        if dates:
            date = row[dates[0]]
            if prose:
                date = _ANNUAL.sub("", _QUANTITY_PERIOD.sub("", date)).strip()
            year = _YEAR_CELL.fullmatch(date)
            if not year or year[1] != claim.year:
                continue
        statuses = [i for i in labels if _STATUS.fullmatch(header[i])
                    or re.search(r"(?:구분|단계|비고)$", header[i])
                    and row[i] in {"", "확정", "확정치", "유효", "잠정", "잠정치", "최종"}]
        restricted = False
        if claim.status:
            if len(statuses) != 1 or row[statuses[0]].removesuffix("치") != claim.status:
                continue
        elif any(row[i] not in {"", "확정", "확정치", "유효"} for i in statuses):
            if not prose:
                continue
            restricted = True
        dimensions = tuple(i for i in labels if i not in statuses)
        names = [row[i] for i in dimensions if i not in temporal]
        for col, (field, field_unit) in values.items():
            if prose and column_periods.get(col, inherited if row_period is None else row_period) != periods:
                continue
            if _matches_subject(claim, year_kind, field, names, caption):
                units = (field_unit, row[unit] if unit is not None else None, *shared_units)
                result = "condition" if restricted else _compare(claim, row[col], units)
                yield _Reading(original, result, col, dimensions, field)


def _record_scope(claim, caption, heading):
    """A generic caption can describe the report while its heading names the source."""
    if not heading or not (claim.statement or claim.direction == "open"):
        return caption
    if not caption:
        return heading
    parts = (re.sub(r"\( *\)|\[ *\]|【 *】", "", s).strip() for s in _caption_parts(_label_text(caption)))
    if all(not _REPORT_LABEL.sub("", part) for part in parts):
        return heading + " · " + caption
    return caption


def _readings(claim, text, tables, *, prose=False, periods=frozenset(), title=""):
    from ._section_notes import adjacent_note, ambiguous_table_context, table_unit_span

    labels = list(re.finditer(r"(?m)^ {0,3}(#{1,6}) +(.+)$", text))
    idx = 0
    path = {}
    heading = ""
    heading_span = None
    for start, end, caption, grid in sorted(tables, key=lambda t: t[0]):
        while idx < len(labels) and labels[idx].end() <= start:
            heading = labels[idx][2].strip()
            depth = len(labels[idx][1])
            path = {k: v for k, v in path.items() if k < depth}
            path[depth] = heading
            heading_span = labels[idx].start(), labels[idx].end() - int(labels[idx][0].endswith("\r"))
            idx += 1
        # A free-standing unit declaration must immediately precede this
        # table. Do not look through a paragraph or another table.
        unit = table_unit_span(text, start)
        # The 분 in 3분기 is not a three-minute measurement.
        label = _QUANTITY_PERIOD.sub(" ", heading) if prose else heading
        if _ambiguous_label(label) or ambiguous_table_context(text, start, end, caption, unit):
            continue
        if prose and (conflicting_publisher(heading + "\n" + caption, claim.source)
                      or claim.year and _PART_YEAR.search(label)):
            continue
        unit_line = text[slice(*unit)] if unit else ""
        scope = _record_scope(claim, caption, heading)
        note = adjacent_note(text, end, len(text)) if prose else None
        headings = (*reversed(path.values()), title) if prose else ()
        for reading in _read_grid(claim, grid, scope, unit_line, prose=prose, periods=periods, headings=headings):
            if note and not reading.result:
                if _compatible_subject(claim, grid, reading, text[slice(*note[0])]) is not False:
                    reading = reading._replace(result="footnote")
                note = None  # Check this table-wide qualifier once, including on repeated rows.
            yield start, end, reading._replace(heading=heading_span if scope != caption else None, unit_line=unit)


def _record_tables(text, tables=None):
    from .query_intent import _parsed_tables

    if tables is None:
        tables = _parsed_tables(text)
    plain, omitted = _iter_plain_tables(text, tables)
    covered = {(left, right) for left, right, _, _ in plain}
    for table in tables or ():
        if table.span not in covered and (grid := record_grid(table)):
            plain.append((*table.span, table.caption.text if table.caption else "", grid))
    return plain, omitted


def row_key(text):
    """Fingerprint only the normalized row index used for section matching."""
    return sha256(_norm_ws(normalize("NFC", text).casefold()).encode()).hexdigest()


def _record_key(row):
    return row_key("\n\x00\n".join(v for v in row if v))


def _source_location(body, source, row, reading, plain, *, note=None, adjacent=None):
    """Keep physical ownership separate from the normalized lexical row key."""
    def digest(span):
        return sha256(body[slice(*span)].encode()).hexdigest()

    cell = row.cells[reading.column]
    location = {
        "table_index": sum(start < source.span[0] for start, *_ in plain),
        "table_char_range": list(source.span), "table_text_sha256": digest(source.span),
        "row_char_range": list(row.span), "row_text_sha256": digest(row.span),
        "cell_char_range": list(cell.span), "cell_text_sha256": digest(cell.span),
    }
    if len(plain) > 1:
        location["multiple_tables"] = True
    for kind, span in (("heading", reading.heading), ("unit", reading.unit_line),
                       ("footnote", note), ("adjacent_text", adjacent)):
        if span:
            location[kind] = {"char_range": list(span), "text_sha256": digest(span)}
    return location


def _at_source(text, span, evidence, source):
    """An index string is never a substitute for the table, row or selected cell."""
    if span is None:
        return False
    start, end = span
    left, right = source["table_char_range"]
    if not evidence:
        # A literal passage must contain the complete original table. A
        # multi-table section needs a local selection even if it fits whole.
        if (source.get("multiple_tables") or source.get("lookup_columns") or not start <= left < right <= end
                or sha256(text[left-start:right-start].encode()).hexdigest() != source["table_text_sha256"]):
            return False
    else:
        cell = "cell_text_sha256" in evidence
        if (source.get("lookup_columns") and not cell
                or evidence["table_char_range"] != [left, right]
                or evidence.get("table_index") != source["table_index"]
                or evidence.get("table_text_sha256") != source["table_text_sha256"]
                or evidence["row_text_sha256"] != source["row_text_sha256"]
                or (evidence.get("row_char_range") if cell else [start, end]) != source["row_char_range"]
                or cell and ([start, end] != source["cell_char_range"]
                             or evidence["cell_text_sha256"] != source["cell_text_sha256"])):
            return False
        if value := source.get("value_char_range"):
            if (not start <= value[0] < value[1] <= end or evidence.get("value_char_range") != value
                    or evidence.get("value_text_sha256") != source["value_text_sha256"]):
                return False
    for kind in ("heading", "unit", "footnote", "adjacent_text", "column_note", "column_note_label"):
        if label := source.get(kind):
            x, y = label["char_range"]
            if evidence:
                if not any(ref["kind"] == kind and ref["char_range"] == [x, y]
                           and "text" in ref and ref["text_sha256"] == label["text_sha256"]
                           and sha256(ref["text"].encode()).hexdigest() == label["text_sha256"]
                           for ref in evidence["context"]):
                    return False
            elif not start <= x < y <= end or sha256(text[x-start:y-start].encode()).hexdigest() != label["text_sha256"]:
                return False
    return True


def contains_record(query, text, key, *, source=None, span=None, evidence=None):
    """Recheck a selected excerpt, including the header of a whole table."""
    if source:
        if not _at_source(text, span, evidence, source):
            return False
        if not evidence:
            return True
    if "\x00" in text:
        if not source or not evidence:
            return False
        if key.startswith("cell/"):
            # The reader appends heading and caption after the local labels.
            _, n, digest = key.split("/")
            return _record_key(text.split("\x00")[:int(n)]) == digest
        return row_key(text) == key
    if not ("|" in text or "<" in text) or not (claim := _claim(query, table=True)):
        return False
    plain, _ = _record_tables(text)
    return any(r.result is None and _record_key(r.row) == key for _, _, r in _readings(claim, text, plain))


def asks_for_annual_record(query):
    return bool((claim := _claim(query, table=True)) and claim.year)


def may_select_record(plan):
    """A parsed calendar year can also be the requested year of a named event."""
    return (not plan.must_include and not plan.exclude_terms and not plan.scope_request.excluded
            and not plan.scope_request.kinds - {"event_year"})


def _reported_units(text):
    from ._section_notes import _PUBLICATION_DATE

    text = _PUBLICATION_DATE.sub("", text)
    return {unit for pattern in (_FIGURE, _WIDE_ALT_VAL_RE, _NOTE_VALUE) for m in pattern.finditer(text)
            if text[m.end():m.end() + 1] not in ("²", "³", "^", "/")
            if m["unit"] and m["unit"] != "년" and (unit := _unit(m["unit"]))}


def _note_subject(text):
    """Compare nouns without changing the quoted year, qualifiers or source offsets."""
    return _norm_ws(_NOTE_MODIFIER.sub(" ", _NOTE_YEAR.sub(" ", text.lstrip("※†‡ \t"))))


def _basis_note(text, reading):
    """A scale or partial reporting window may apply to the entire series."""
    from ._section_notes import _BASIS, _GENERAL_MEASURE, _NOTE
    from ._table_focus import mentions_label

    if not _BASIS.search(text):
        return False
    words = _NOTE.sub("", _note_subject(text), count=1).strip()
    if _BASIS.match(words) or _GENERAL_MEASURE.match(words) or mentions_label(words, reading.field):
        return True
    return any(re.match(re.escape(_label_text(reading.row[i])) + r"[은는이가] ", words)
               for i in reading.dimensions)


def _compatible_subject(claim, grid, record, note):
    """One unrelated clause cannot cancel a qualification on the requested cell."""
    note = normalize("NFC", note)
    if not note.startswith(("※", "†", "‡")):
        return _clause_subject(claim, grid, record, note)
    clauses = _NOTE_BREAK.split(note, maxsplit=8)
    if len(clauses) > 8:
        return None
    decisions = {_clause_subject(claim, grid, record, part) for part in clauses}
    return decisions.pop() if len(decisions) == 1 else None


def _clause_subject(claim, grid, record, note):
    """Check explicit field names even if the competing field is absent from this grid."""
    from ._section_notes import _PUBLICATION_DATE
    from ._table_focus import mentions_label

    note = _PUBLICATION_DATE.sub("", note)
    if any(year != claim.year for year in _CAPTION_YEAR.findall(note)):
        return False
    # A year has its own scope check. It is not a replacement amount
    # belonging to the word that precedes it.
    note = _note_subject(note)
    uncertain = False
    for label in _NOTE_LABEL.finditer(note):
        word = label[1]
        if label[2] and claim.unit and _unit(label[2]) != claim.unit:
            return False
        if (_AGGREGATE.fullmatch(word) or word in {"단위", "배율", "기간"}
                or word == "아니라" and _CORRECTED_TO.search(note)):
            continue
        before_value = _BEFORE_VALUE.match(note, label.end())
        if _METRIC_END.search(word) or before_value:
            if not _GENERIC.fullmatch(word):
                if word not in claim.subject and word not in record.field and word != record.field + "량":
                    return False
                continue
            # A generic "count" can be qualified by a different action.
            prefix = note[:label.start()].rstrip().rpartition(" ")[2]
            if (before_value and prefix.isalpha() and prefix not in claim.subject
                    and not re.fullmatch(r"실제|최종|정정(?:된)?|수정(?:된)?|해당|전체|총", prefix)):
                return False
    if record.field:
        # A named subject immediately before the metric must itself be part
        # of the request, even when the other subject has no row in the grid.
        if match := re.search(r"(?<!\w)" + re.escape(record.field), note):
            before = note[:match.start()]
            before = re.sub(r"^ *(?:단|다만|정정|수정|해당)(?=[ ,，:：])", "", before)
            subject = _norm_ws(before.strip(" ,，:：")).removesuffix("의")
            if subject and subject not in claim.subject:
                if not any(mentions_label(subject, _label_text(record.row[i])) for i in record.dimensions):
                    return False
                uncertain = True
    for col in record.dimensions:
        target = _label_text(record.row[col])
        for value in {_label_text(row[col]) for row in grid[1:]} - {target}:
            if mentions_label(note, value):
                return False
    for col, label in enumerate(grid[0]):
        if col == record.column or col in record.dimensions:
            continue
        name = _label_text(label)
        if (_YEAR_HEADER.fullmatch(name) or INDEX_LABEL.fullmatch(name)
                or _STATUS.fullmatch(name) or name == "단위"):
            continue
        if (field := _FIELD.fullmatch(name)) and mentions_label(note, field[1]):
            return False
    return None if uncertain else True


def _record_note(claim, grid, record, note):
    """Only a unique matching marker can attach a footnote to the value."""
    mark = _FOOTNOTE.search(_label_text(record.row[record.column]))
    return bool(mark and note.startswith(mark[0])
                and sum(cell.count(mark[0]) for row in grid for cell in row) == 1
                and (not claim.unit or _reported_units(normalize("NFC", note)) <= {claim.unit})
                and _compatible_subject(claim, grid, record, note))


def _outside_context(body, start, end, claim, grid, reading):
    """A nearby condition or countervalue is context, not an inferred footnote."""
    from ._section_notes import _CONDITION, _MEASUREMENT_NOTE, _NOTE, adjacent_measurement_text
    from ._table_focus import mentions_label

    selected = None
    edge = reading.unit_line[0] if reading.unit_line else start
    for prior, position in ((False, end), (True, edge)):
        if not (candidate := adjacent_measurement_text(body, position, before=prior)):
            continue
        span, complete = candidate
        text = normalize("NFC", body[slice(*span)])
        marked = text.startswith(("※", "†", "‡"))
        if marked and any(text[0] in value for row in grid for value in row):
            continue
        metric = reading.field and mentions_label(text, reading.field)
        if prior and (not metric or claim.year not in _CAPTION_YEAR.findall(text) or marked):
            continue
        subject = any(mentions_label(text, _label_text(reading.row[i])) for i in reading.dimensions)
        basis = _basis_note(text, reading)
        qualified = basis or (not marked and (_NOTE.match(text) or metric)
                              and (_CONDITION.search(text) or _MEASUREMENT_NOTE.search(text)))
        units = _reported_units(text)
        if not (qualified or units and (metric or subject or marked) or not complete and marked and metric):
            continue
        if not complete:
            return False
        same_subject = _compatible_subject(claim, grid, reading, text)
        if same_subject is False:
            continue
        if (same_subject is None or selected or not basis and claim.unit and units - {claim.unit}
                or not (subject or metric or qualified)):
            return False
        selected = span
    return selected


_CORRECTED_TO = re.compile(
    r"으?로 *(?:(?:정정|수정)(?:합니다|한다|됩니다| *완료|(?:했|됐|되었|하였)(?:다|습니다))?|"
    r"바로잡(?:습니다|는다|았(?:습니다|다))|고칩니다|고쳤(?:다|습니다))[.。]?$"
)
_INVALIDATION = r"(?:오류|오기|무효(?: *처리)?|철회|취소|폐기|보류|미확정|잠정(?:치)?)"
_DENIED_CHANGE = re.compile(
    _INVALIDATION + r"(?:[이가]? *(?:아니[다라며고]|아닌|아님|아닙니다|없습니다)|(?:하|되)지 *않(?:았)?(?:다|습니다))(?!\w)"
)
_NOTE_VALUE = re.compile(
    rf"(?<![\w.,+−±~-])({_NUMBER}) *(?P<unit>(?:[십백천만억조]{{1,2}} +)?[가-힣A-Za-zµ°℃%²³/㎡㎥]{{1,12}}?)"
    r"(?=(?:에서|으?로|입니다|이?다|[은는이가을를])?(?![\w^/]))"
)
_CORRECTION_LABEL = re.compile(r"^[※†‡ ]*(?:정정문?|수정|정오표) *[.:：]")


def _note_allows(text, unit, original, assertion, refute):
    """Citing a withdrawn figure is relevant to a challenge, not a replacement."""
    from ._section_notes import _PUBLICATION_DATE

    # Compare the written unit by the same key as the cell. Searching for
    # the normalized spelling alone would miss a different count in 매 or ㎡.
    expected = (_unit(unit) or unit) if isinstance(unit, str) else unit
    amounts = []
    text = _PUBLICATION_DATE.sub("", text)
    for value in _NOTE_VALUE.finditer(text):
        if (_unit(value["unit"]) or value["unit"]) == expected:
            amounts.append(value)
        elif value["unit"] not in {"년", "년도", "월", "일"}:
            return False
    suffix = text[amounts[-1].end():] if amounts else ""
    labelled = _CORRECTION_LABEL.match(text)
    remaining, denials = _DENIED_CHANGE.subn(" ", text)
    if amounts and (_CORRECTED_TO.fullmatch(suffix) or labelled and re.fullmatch(r"(?:입니다|이?다)[.。]?", suffix)):
        new = amounts.pop()
        if re.search(r"(?:약|이상|[~∼～±–]) *$", text[:new.start()]):
            return False
        observed = new[1]
    elif re.search(_INVALIDATION, remaining):
        observed = None
    elif denials:
        observed = original
    else:
        return False
    if len(amounts) > 1 or any(_decimal(m[1]) != _decimal(original) for m in amounts):
        return False
    if observed is None:
        return refute and _decimal(assertion) == _decimal(original)
    return (_decimal(assertion) == _decimal(observed)) != refute


def _corrected_reading(claim, record, note, *, nearby=False):
    """Keep both figures for review when an explicit revision reverses the numeric match."""
    if (not note or record.result not in {None, "footnote", "value", "matching_value"}
            or claim.start or claim.margin or claim.bound):
        return record
    original = _label_text(record.row[record.column])
    if not (old := _VALUE.fullmatch(_FOOTNOTE.sub("", original))):
        return record
    marked = _FOOTNOTE.search(original)
    if ((marked or nearby) and claim.unit and claim.number and claim.direction in {"support", "refute"}
            and (_CORRECTION_LABEL.match(note) or re.search(_INVALIDATION, note) and not _CORRECTED_TO.search(note))):
        if not _note_allows(note, claim.unit, old["number"], claim.number, claim.direction == "refute"):
            return record._replace(result="matrix_scope")
        return record._replace(result="footnote" if marked else None)
    # A record with an explicit correction can still be inspected together
    # with that correction. Retain the existing weak grade and both texts.
    if record.result not in {"value", "matching_value"}:
        return record
    if nearby and not marked:
        return record._replace(result=None)
    if not claim.unit or not claim.number or not re.search(r"정정|바로잡|수정", note):
        return record
    changes = [m for m in _FIGURE.finditer(note) if m["unit"] and _unit(m["unit"]) == claim.unit]
    if len(changes) != 1:
        return record
    change, = changes
    if change["start"] or change["margin"] or change["bound"]:
        return record
    value = _decimal(change["number"])
    if value == _decimal(old["number"]) or (value == _decimal(claim.number)) != (claim.direction == "support"):
        return record
    return record._replace(result="footnote" if marked else None)


def bound_record(query, table, *, heading="", whole=False, note="", unit_line="", nearby=False):
    """Locate a physical record, explicitly blocking a detached marked quantity."""
    if not (claim := _claim(query, table=True)) or not (grid := record_grid(table)):
        return None
    lookup = claim.statement or claim.direction == "open"
    if whole and (not lookup or _ROW.search(re.sub(r"줄 +수", " ", query)) or not table.caption):
        return None
    scope = _record_scope(claim, table.caption.text if table.caption else "", heading.lstrip("# "))
    if _ambiguous_label(heading) or table.caption and not table.caption.quote_span:
        return None
    readings = list(_read_grid(claim, grid, scope, unit_line))
    if len(readings) != 1:
        return None
    record, = readings
    record = _corrected_reading(claim, record, note, nearby=nearby)
    if record.result not in (None, "footnote") or not physical_record(table, record.row):
        return None
    if record.result == "footnote":
        if whole:
            return None
        if not _record_note(claim, grid, record, note):
            return record._replace(result="missing_note")
    elif not nearby and note.startswith(("※", "†", "‡")) and not any(note[0] in v for row in grid for v in row):
        return record._replace(result="missing_note")
    return record


def _context_unclear(claim, labels, outside):
    if _AGGREGATE.search(claim.subject):
        labels = _AGGREGATE.sub(" ", labels)
    if (conflicting_publisher(labels, claim.source) or _WIDE_SUMMARY_HEAD_RE.search(labels)
            or any(m[0] not in claim.subject for m in _CONDITIONAL.finditer(outside))):
        return True
    for line in outside.splitlines():
        if not _CONTEXT_CHANGE.search(line):
            continue
        if (re.search(r"\d|수치|값|집계|단위|상자|수량|(?:위|해당) *표|정정 *공지", line)
                or any(word in line for word in claim.subject.split() if len(word) >= 2)):
            return True
    return False


def _possibly_table_only(claim, outside, plain):
    # A separate paragraph may support a general quotation. Do not treat an
    # unrelated table on the same page as a condition on that paragraph.
    keys = {word[:2] for word in claim.subject.split() if len(word) >= 2}
    if claim.number:
        from ._korean_year_table import _num_token_regex
        value = re.compile(_num_token_regex(_decimal(claim.number)))
        for line in outside.splitlines():
            if (not line.lstrip().startswith(("#", "※", "†", "‡")) and not _CONTEXT_CHANGE.search(line)
                    and value.search(line) and any(key in line for key in keys)):
                return False
    return any(key in normalize("NFC", cell) for _, _, _, grid in plain for row in grid for cell in row for key in keys)


def _single_package_measure(grid, target):
    """Another column may count the contents of the same packages."""
    header, *rows = grid
    if len(header) != 3 + int("단위" in header):
        return False
    fields = [i for i, h in enumerate(header) if h != "단위"]
    dates = [i for i in fields if _YEAR_CELL.fullmatch(target[i]) and header[i].endswith(("년도", "연도"))]
    names = [i for i in fields if re.fullmatch(r"[가-힣][가-힣 ]{1,79}", target[i])]
    if len(dates) != 1 or len(names) != 1:
        return False
    date, name = dates[0], names[0]
    key = target[name].replace(" ", "")
    for row in rows:
        if row is target:
            continue
        year = _YEAR_CELL.fullmatch(row[date])
        other = row[name].replace(" ", "")
        if not year or (year[1] == target[date][:4] and (key in other or other in key)):
            return False
    return True


def _unreadable_lookup(claim, body, tables):
    """An open annual question still needs an interpretable field and date."""
    from .query_intent import _mask_ranges

    if not tables or not claim.year or claim.direction != "open":
        return False
    if claim.year in _mask_ranges(body, sorted(t.span for t in tables)):
        return False
    for table in tables:
        if not any(claim.year in c.text for row in table.rows for c in row.cells):
            continue
        for row in table.rows:
            if row.header and any((field := _FIELD.fullmatch(c.text)) and field[1] in claim.subject
                                  for c in row.cells if c.available):
                return True
    return False


def quantity_evidence(query, body, tables, title):
    """Do not turn an incomplete table match into a contradiction or a positive."""
    from ._section_notes import _pipe_source, adjacent_note, pipe_caption
    from .query_intent import _mask_ranges, _parsed_tables

    if not (claim := _claim(query, table=True)):
        return TableEvidence()
    if tables is None:
        tables = _parsed_tables(body)
    literal = _TABLE.search(query) or _ROW.search(query)
    plain, omitted = _record_tables(body, tables)
    if not plain:
        if ((_TABLE.search(query) or claim.statement and (tables or omitted)) and claim.direction == "support"
                or _unreadable_lookup(claim, body, tables)):
            return TableEvidence(unresolved="structure")
        return TableEvidence()
    outside = _mask_ranges(body, sorted((start, end) for start, end, _, _ in plain))
    if not literal and not _possibly_table_only(claim, outside, plain):
        return TableEvidence()
    captions = "\n".join(caption for _, _, caption, _ in plain)
    labels = captions + "\n" + "\n".join(s for s in outside.splitlines() if s.lstrip().startswith("#"))
    if omitted:
        return TableEvidence(unresolved="context")
    readings = list(_readings(claim, body, plain))
    other_units = False
    if (claim.unit and len(readings) > 1 and len({a for a, _, _ in readings}) == len(readings)):
        # Distinct tables can count the same items in different units.
        # Retain only an unambiguous literal match as a lead, never assume
        # that an unrequested scale converts to the same observation.
        candidates = [r for r in readings if r[2].result not in {"unit", "packaging"}]
        if len(candidates) == 1 and candidates[0][2].result in {None, "footnote"}:
            readings = candidates
            other_units = True
    if len(readings) != 1:
        return TableEvidence(unresolved="multiple" if readings else "scope")
    start, end, reading = readings[0]
    source = next((t for t in tables or () if t.span == (start, end)), None)
    grid = next(grid for a, b, _, grid in plain if (a, b) == (start, end))
    if not source and body[start:end].lstrip(" ").startswith("|"):
        lines = body[start:end].splitlines(keepends=True)
        source = _pipe_source(body, (start, end), lines, pipe_caption(lines))
        if record_grid(source) != grid:
            return TableEvidence(unresolved="structure")
    if (not source or not (row := physical_record(source, reading.row))
            or source.caption and not source.caption.quote_span):
        return TableEvidence(unresolved="structure")
    note = adjacent_note(body, end, len(body), measurement=reading.field if reading.result == "footnote" else "")
    adjacent = _outside_context(body, start, end, claim, grid, reading)
    if adjacent is False:
        return TableEvidence(unresolved="matrix_scope")
    if adjacent or note:
        reading = _corrected_reading(claim, reading, normalize("NFC", body[slice(*(adjacent or note[0]))]),
                                     nearby=bool(adjacent))
        if reading.result == "matrix_scope":
            return TableEvidence(unresolved="matrix_scope")
    cell = compact_measurement(source, reading)
    key = f"cell/{len(cell.labels)}/{_record_key(cell.labels)}" if cell else _record_key(reading.row)
    if reading.result == "footnote":
        if (note and note[1] and body[start:end].count(note[1]) == 1
                and _record_note(claim, grid, reading, body[slice(*note[0])])):
            # A qualifying note must travel with its own marked record.
            # Keep the row as a lead without certifying the qualified value.
            return TableEvidence(unresolved="footnote", row_key=key,
                                 location=_source_location(body, source, row, reading, plain, note=note[0]))
        return TableEvidence(unresolved="footnote")
    if adjacent and reading.result is None:
        return TableEvidence(unresolved="context", row_key=key,
                             location=_source_location(body, source, row, reading, plain, adjacent=adjacent))
    if note and note[1] and note[1] not in body[start:end]:
        return TableEvidence(unresolved="context")
    if _context_unclear(claim, labels, captions + "\n" + outside):
        return TableEvidence(unresolved="context")
    if (reading.result == "value" and claim.support_only and claim.year and len(plain) == 1
            and not (claim.start or claim.margin or claim.bound)
            and not re.search(r"[\d|<>]|예시|추정|잠정|예정|정정|변경", outside)
            and (amount := _VALUE.fullmatch(reading.row[reading.column]))
            and abs(_decimal(amount["number"])) != abs(_decimal(claim.number))):
        # Only the identified source row supplies the countervalue. A missing
        # population, different unit or merely unsigned magnitude cannot.
        return TableEvidence(conflict="table_value_mismatch")
    # Only a unique, plain record with no alternative quantity can establish
    # a literal packaging mismatch. It says nothing about how many items fit.
    if (reading.result == "packaging" and claim.direction == "support" and len(plain) == 1 and claim.year
            and not (claim.bound or claim.start or claim.margin)
            and QUOTE.search(query) and literal and (claim.source in outside or claim.source in title)
            and _single_package_measure(plain[0][3], reading.row)
            and not re.search(r"[\d|<>]|예시|환산|단위 *[:：당]|상자당|묶음당", outside + captions)):
        return TableEvidence(conflict="table_unit_mismatch")
    if reading.result:
        return TableEvidence(unresolved=reading.result)
    if cell or claim.statement or claim.direction == "open" or end - start > 500 or literal and (len(body) > 500 or len(plain) > 1):
        return TableEvidence(unresolved="multiple" if other_units else None, row_key=key,
                             location=_source_location(body, source, row, reading, plain))
    return TableEvidence()
