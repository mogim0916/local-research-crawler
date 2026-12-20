"""Read explicit intersections in Korean count and catalogue tables.

Only the stored table can supply a value. Selection is scoped to one complete
record and the exact field and label coordinates used to identify it.
"""

from hashlib import sha256
import re
from typing import NamedTuple
from unicodedata import normalize

from ._korean_table_grounding import (
    _CAPTION_YEAR, _CHECK, _CONTEXT_CHANGE, _EMPHASIS, _FIGURE, _MARKS, _NOTE_BREAK, _NOTE_MODIFIER, _PART_YEAR, _REBUT,
    _UNAVAILABLE, _UNIT_LABEL, _Reading, _ambiguous_label, _basis_note, _compatible_subject,
    _consume_label, _record_key, _record_note, _source_location, _unit,
)
from ._korean_table_layout import Measurement
from ._korean_year_table import _NUMBER, TableEvidence, _decimal
from ._section_notes import (
    _pipe_source, adjacent_measurement_text, adjacent_note, ambiguous_table_context, pipe_caption,
    table_unit_span,
)


_SESSION = re.compile(r"(?<!\d)(?:제 *)?([1-9]\d{0,2}) *(기|회(?:차)?|차)(?![가-힣]{3})")
_DATE = re.compile(r"(?<!\d)(1[0-2]|0?[1-9]) *(?:월 *|[./-] *)(3[01]|[12]\d|0?[1-9]) *(?:일|(?!\d))")
_NOTE_LIMIT = re.compile(
    rf"(?:{_SESSION.pattern}|{_DATE.pattern}) *(?:[을를] *)?(?:포함|제외|이전|이후|부터|까지|기준)"
)
_OPERATING_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2}) *(?:년|[./-])")
_ROLE = r"모집|정원|신청|접수|등록|대기|참석|참여|예약"
_COUNT_FIELD = re.compile(rf"({_ROLE}) *(?:자 *수|인원|자|수|(?=은|는|이|가| *몇 *명))")
_COUNT_HEADER = re.compile(rf"(?:실제 *)?({_ROLE}) *(?:자 *수|인원|자|수)? *(?:\( *명 *\))?")
_NOTE_COLUMN = re.compile(
    r"비고|조건|설명|적용 *기간|상태|개설 *여부|(?:유의|주의|참고) *사항|적용 *기준|정정 *(?:내용|사항)"
)
_PEOPLE = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+) *명"
_NOTE_ROLE = re.compile(rf"({_ROLE}) *(?=자|수|(?:한|된)? *인원|[은는이가:：]|{_PEOPLE})")
_PAIR = re.compile(
    rf"(?:(?:\*[^*]{{1,32}}\*|[가-힣]{{2,12}}현황) *)?"
    rf"({_ROLE}) */ *({_ROLE}) *[:：] *({_PEOPLE}) */ *({_PEOPLE})"
)
_YEAR = re.compile(r"((?:19|20)[0-9]{2})(?: *년도?)?")
_ADJACENT_YEARS = re.compile(
    r"(?<!\d)(?:19|20)\d{2}(?: *년도?)?\s*(?:\||</th>\s*<th\b[^>]{0,180}>)\s*(?:19|20)\d{2}(?!\d)", re.I,
)
_COUNT_SUFFIX = r"수량|건수|횟수|인원|권수|개수|장수|량|수"
_MATRIX_TITLE = re.compile(r"([\w ·-]{2,140}?) *\( *(?:단위 *[:：] *)?([가-힣A-Za-zµ°℃%²³/]{1,12}) *\)")
_DIGITS = "영일이삼사오육칠팔구"
_SPELLED_YEAR = re.compile(
    rf"(?<!\w)(일?천구백|이천)(?:([{_DIGITS[2:]}]?)십)?([{_DIGITS[1:]}]?) *년(?=[도에의은을이\s,.?!]|$)"
)
_REQUEST_END = re.compile(
    r"(?:찾아|알려|보여|뽑아|뽑자|붙여|제시|인용|옮겨|발췌|입증|뒷받침|지지|반박|반증|확인|검증|정리|필요)"
    r"(?:해|해줘|하는|할|하다|합니다|하세요|주세요|줘|줘요|해줘요|해주세요|줄래요?)?"
    r"|줘|주세요|줄래요?|주실래요?|부탁(?:해|합니다)|싶어(?:요)?|맞는지|맞나요?|사실인지|얼마(?:인가요?|인지)?"
)
_REQUEST_OBJECT = re.compile(
    r"(?:이|그|해당|직접|정확한|그대로|정정|최종|원문|기록|내용|말|설명|진술|자료|데이터|표|값|수치|출처|부분|문장|구절|주장|근거|증거)"
    r"(?:에서|으로|[은는이가의을를에로])?만?"
)
_ACTION_YEAR = re.compile(r"([가-힣]{2,12}) *연도")
_ACTION_COUNT = re.compile(rf"([가-힣]{{2,12}}?) *(?:{_COUNT_SUFFIX}) *\( *([가-힣A-Za-z%]{{1,12}}) *\)")
_NUMBER_CELL = re.compile(rf"({_NUMBER})([※†‡]?)")
_COURSE_ID = re.compile(r"(?:교?과목|교과|학수|강좌) *(?:번호|코드)")
_COURSE_NAME = re.compile(r"(?:교?과목|교과|강좌) *명(?: *\(.*\))?$")
_TERM = re.compile(r"(?<!\d)(?:[1-9]|전체|전) *학(?:년|기)")
_CODE = re.compile(r"(?<![a-zA-Z0-9])[A-Za-z]{1,8}[- ]?[0-9]{2,6}(?![a-zA-Z0-9])")
_CAUTION = re.compile(r"예시|가상|정정|잠정|철회|미확정|변경 *(?:전|중)|상위|최다|최대|최소|순위|비교|대조")
_MULTI = re.compile(r"각각|비교|차이|합산|환산|변환|대조")
_SUMMARY = re.compile(r"총계|합계")
_AMOUNT = re.compile(rf"({_NUMBER}) *(학점|시간|점|명|건|회|권|원) *(이상|이하|미만|초과)?")
_PLAIN_HEADING = re.compile(r"(?m)^ {0,3}#{1,6} +([^#\r\n<>\[\]\x60|]{2,180})\r?$")


def _text(value):
    return " ".join(normalize("NFC", value).split())


def _named(text, name):
    """Exact words with punctuation, Korean particles and optional spacing."""
    words = re.findall(r"[가-힣A-Za-z0-9]+", name)
    if not words or len(name) > 180 or len(words) > 16:
        return False
    pattern = r"[\s()·/‘’“”'\-]*".join(map(re.escape, words))
    return bool(re.search(r"(?<!\w)" + pattern + r"(?:에서|에서는|에는|은|는|의|이|가|을|를|도|에)?(?!\w)", text, re.I))


class _Choice(NamedTuple):
    column: int
    keys: tuple[int, ...]
    field: str
    year: str | None = None
    unit: str = ""
    value: tuple[int, int] | None = None
    weak: str | None = None
    heading: tuple[int, int] | None = None
    guide: tuple[int, int] | None = None
    notes: tuple = ()
    assertion: str | None = None


class _NoteClaim(NamedTuple):
    subject: str
    year: str | None
    unit: tuple | None


def _shape(table):
    if (table.quoted or table.withheld or not 2 <= len(table.rows) <= 1024
            or table.caption and not table.caption.quote_span):
        return None
    width = len(table.rows[0].cells)
    if not 2 <= width <= 32:
        return None
    for n, row in enumerate(table.rows):
        if (not row.available or row.header != (n == 0) or len(row.cells) != width or row.group[0] == "tfoot"
                or any(c.headers is not None or c.rowspan != 1 or c.colspan != 1 or not c.available
                       or c.scope not in ("", "col" if n == 0 else "row")
                       or (not n and (not c.header or not c.quote_span))
                       or (n and j and c.header) for j, c in enumerate(row.cells))):
            return None
    head = tuple(_text(c.text) for c in table.rows[0].cells)
    if not all(head) or len(set(head)) != width:
        return None
    return head


def _sources(body, tables):
    from .query_intent import _parsed_tables
    from .scrape_fields import _pipe_tables

    sources = list((_parsed_tables(body) if tables is None else tables) or ())
    if "|" in body and body.count("|") <= 8192 and not re.search(r"\r(?!\n)", body):
        omitted = []
        for item in _pipe_tables(body.replace(r"\~", " ~"), omitted):
            span = item["start"], item["end"]
            if any(t.span[0] < span[1] and span[0] < t.span[1] for t in sources):
                continue
            lines = body[slice(*span)].splitlines(keepends=True)
            sources.append(_pipe_source(body, span, lines, pipe_caption(lines), lookup=True))
    return sorted(sources, key=lambda t: t.span)


def lookup_measurement(layout, location):
    """Revalidate the selected axes in the same physical layout as the reader."""
    selected = location["lookup_columns"]
    for row, cells, owners in layout.rows:
        if list(row.span) != location["row_char_range"] or owners:
            continue
        if not all(0 <= i < len(cells) for i in selected):
            return None
        value = cells[selected[0]]
        linked = layout.applicable(value)
        if not linked or list(value.cell.span) != location["cell_char_range"] or value.cell.header:
            return None
        columns = tuple(s for s in layout.columns if s.left in selected)
        keys = tuple(cells[i] for i in selected[1:] if cells[i] not in linked)
        if (len(columns) != len(selected) or not any(s in linked and s.left == value.left for s in columns)
                or any(not s.cell.quote_span or not s.cell.text for s in (*keys, *linked, value))):
            return None
        return Measurement(value, keys, tuple(linked), columns, None)
    return None


def _requested_measure(query, owner, field, unit):
    return (_named(query, owner)
            and re.search(rf"(?<!\w){re.escape(field)} *(?:{_COUNT_SUFFIX}|[했하된받]|(?!\w))", query)
            and re.search(rf"(?:몇|{_NUMBER}) *{re.escape(unit)}(?=$|\W|[이을를인야라에])", query))


def _dated_actions(query, table, head, year):
    """A registration date cannot select a receipt count, even on the same row."""
    if not table.caption or head[0] not in {"품목", "항목", "자료명", "종류", "구분"}:
        return
    dates = {i: m[1] for i, h in enumerate(head) if (m := _ACTION_YEAR.fullmatch(h))}
    counts = {i: m.groups() for i, h in enumerate(head) if (m := _ACTION_COUNT.fullmatch(h))}
    if (len(dates) < 2 or len(dates) + len(counts) != len(head) - 1
            or len(set(dates.values())) != len(dates)):
        return
    title = _text(table.caption.text)
    if _ambiguous_label(title) or _CAUTION.search(title) or _PART_YEAR.search(title):
        return
    owner = re.sub(r" +(?:(?:연도별|연간) *)?(?:기록|자료|통계|현황|대장|원부|목록)$", "", title)
    for col, (field, unit) in counts.items():
        if field not in dates.values() or not _requested_measure(query, owner, field, unit):
            continue
        date = next(i for i, name in dates.items() if name == field)
        for row in table.rows[1:]:
            label = _text(row.cells[0].text)
            written = _YEAR.fullmatch(_text(row.cells[date].text))
            if (written and written[1] == year and _named(query, label)
                    and _NUMBER_CELL.fullmatch(_text(row.cells[col].text))):
                yield row, _Choice(col, (0, date), field, year, unit, weak="scope")


def _written_year(match):
    """Only unambiguous Sino-Korean calendar years in the existing 1900–2099 range."""
    base = 2000 if match[1] == "이천" else 1900
    tens = _DIGITS.index(match[2] or "일") if match[2] is not None else 0
    return f"{base + 10 * tens + _DIGITS.index(match[3] or '영')}년"


def _matrix_subject(query, unit):
    """Separate the lookup instruction and asserted value without modifying the query plan."""
    from ._table_focus import _UNIT_NAMES

    words = _MARKS.sub(" ", query).strip(" .?!。？！").split()
    if words and _REQUEST_END.fullmatch(words[-1]):
        while words and (_REQUEST_END.fullmatch(words[-1]) or _REQUEST_OBJECT.fullmatch(words[-1])):
            words.pop()
    subject = re.sub(_CAPTION_YEAR.pattern + r"(?:에는|[에의은을])?", " ", " ".join(words))
    symbol = _UNIT_NAMES.get(unit, unit)
    units = "|".join(map(re.escape, [symbol, *(n for n, s in _UNIT_NAMES.items() if s == symbol and n != s)]))
    amount = re.compile(
        rf"(?<![\w.+−-])({_NUMBER}|몇) *(?:{units})"
        r"(?:이?다|입니다|(?:이었|였)(?:다|습니다)|이?라[는고]|인가요?|입니까|인지|이야|예요|이에요|으?로|[이는은을를나])?(?!\w)"
    )
    figures = list(amount.finditer(subject))
    if len(figures) > 1:
        return None
    number = None
    if figures:
        m, = figures
        number = None if m[1] == "몇" else m[1]
        prefix = re.sub(r"(?<!\w)(?:값|수치)(?:은|는|이|가)? *$", "", subject[:m.start()])
        subject = prefix + " " + subject[m.end():]
    return _text(subject.strip(" .?!。？！")), number


def _matrix_owner(subject, title, field):
    """An axis-only question is possible. A named question needs its entire local subject."""
    if not subject:
        return True
    # A verb can express the operation named by a quantity heading.
    if field and re.search(rf"(?<!\w){re.escape(field)}(?:했|한|하|량)", subject):
        subject = re.sub(rf"(?<!\w){re.escape(field)}(?:했[가-힣]{{0,6}}|한|하나요?|량[은는이가]?)", field, subject)
        title = re.sub(rf"({re.escape(field)}) *(?:{_COUNT_SUFFIX})$", r"\1", title)
    for word in sorted(title.split(), key=len, reverse=True):
        if (subject := _consume_label(subject, word)) is None:
            return False
    # The object can repeat the product named by its producer.
    product = re.sub(r"[을를의]$", "", subject)
    return not subject or len(product) >= 2 and any(w.startswith(product) for w in title.split()[:-1])


def _matrix_title(body, table):
    if not table.caption or len(table.caption.text) > 180:
        return None
    title = _EMPHASIS.sub(r"\2", _text(table.caption.text))
    unit = table_unit_span(body, table.span[0])
    separate = _UNIT_LABEL.search(body[slice(*unit)]) if unit else None
    metric = _MATRIX_TITLE.fullmatch(title)
    if metric and not unit:
        return metric.groups()
    if separate and not metric and re.fullmatch(r"[\w ·-]{2,140}", title):
        return title, separate[1]
    if metric and separate and metric[2] == separate[1]:
        return metric.groups()
    return None


def _year_matrix(query, body, table, head, year, metric):
    dates = [m[1] for name in head[1:] if (m := _YEAR.fullmatch(name))]
    if year not in dates or len(set(dates)) != len(dates):
        return
    name, unit = metric
    if _ambiguous_label(name) or _PART_YEAR.search(name) or _CAUTION.search(name):
        return
    if any(h.isdigit() for h in head[1:]) and not re.search(r"연간|연도별", name):
        return
    if not (request := _matrix_subject(query, unit)):
        return
    subject, number = request
    name = re.sub(r"(?<!\w)(?:연간|연도별) +", "", name)
    field = re.sub(r"(?: +|(?<=[가-힣]{2}))(?:수량|건수|횟수|인원|권수|개수|장수|량)$", "", name).split()[-1]
    before = table.span[0]
    headings = list(_PLAIN_HEADING.finditer(body, max(0, before - 700), before))
    heading = headings[-1] if headings and not body[headings[-1].end():before].strip() else None
    col = dates.index(year) + 1
    for row in table.rows[1:]:
        label = _text(row.cells[0].text)
        remaining = _consume_label(subject, label)
        value = _text(row.cells[col].text)
        unavailable = not number and _UNAVAILABLE.fullmatch(value)
        if len(label) < 2 or remaining is None or not (unavailable or _NUMBER_CELL.fullmatch(value)):
            continue
        scope = None
        metric_only = len(name.split()) > 2 and _consume_label(remaining, " ".join(name.split()[-2:])) == ""
        if not metric_only and not _matrix_owner(remaining, name, field):
            if not heading or (remaining := _consume_label(remaining, _text(heading[1]))) is None:
                continue
            if not _matrix_owner(remaining, name, field):
                continue
            scope = heading.start(), heading.end() - int(heading[0].endswith("\r"))
        weak = "scope" if number or "몇" in query or _REBUT.search(query) or unavailable or metric_only else None
        yield row, _Choice(col, (0,), field, year, unit, weak=weak, heading=scope, assertion=number)


def _identity(text):
    return {(int(n), kind.removesuffix("차") if kind == "회차" else kind)
            for n, kind in _SESSION.findall(text)}


def _dates(text):
    return {(int(month), int(day)) for month, day in _DATE.findall(text)}


def _count_note(text, role, value, heading):
    """A repeated number alone cannot establish which count a note corrects."""
    roles = set(_NOTE_ROLE.findall(text))
    number = re.sub(r"\D", "", value)
    repeated = any(number == re.sub(r"\D", "", amount) for amount in re.findall(_PEOPLE, text))
    if not _NOTE_COLUMN.fullmatch(heading):
        return repeated and role in roles and _CONTEXT_CHANGE.search(text) and not _COUNT_HEADER.fullmatch(heading)
    if roles:
        return role in roles
    if re.fullmatch(r"(?:정정|수정|검토) *중|미확정|잠정치?", text):
        return True
    return (repeated or "집계" in text) and (
        _CONTEXT_CHANGE.search(text) or re.search(r"아닌|잘못|제외|포함|한정|→", text))


def _session_rows(query, body, table, head, role):
    wanted, days = _identity(query), _dates(query)
    years = set(_OPERATING_YEAR.findall(query))
    if len(wanted) != 1 or len(days) > 1 or len(years) > 1:
        return
    name_cols = [i for i, h in enumerate(head) if re.search(r"(?:기수|회차|차수|강좌|과정|프로그램|구분)", h)]
    date_cols = [i for i, h in enumerate(head) if re.search(r"(?:운영|행사|개최|수업|교육|진행)(?:일|기간)|날짜", h)]
    notes = [i for i, h in enumerate(head) if _NOTE_COLUMN.fullmatch(h)]
    if not name_cols:
        return
    for row in table.rows[1:]:
        labels = [_text(c.text) for c in row.cells]
        names = " ".join(labels[i] for i in name_cols)
        if _identity(names) != wanted:
            continue
        schedule = " ".join(labels[i] for i in date_cols)
        dates = _dates(names) or _dates(schedule)
        row_years = set(_OPERATING_YEAR.findall(names + " " + schedule))
        if days and days != dates or years and years != row_years:
            continue
        plain = re.sub(r"\*[^*]+\*|(?:제 *)?\d+ *(?:기|회차?|차)", " ", names)
        topics = re.findall(r"[가-힣]{2,}", plain)
        if topics and not all(_named(query, word) for word in topics):
            continue
        for i, c in enumerate(row.cells):
            if not c.plain_span or c.header or i in notes:
                continue
            raw = body[slice(*c.plain_span)]
            if pair := _PAIR.fullmatch(raw.strip()):
                roles = pair[1], pair[2]
                if roles.count(role) != 1:
                    continue
                x, y = pair.span(3 + roles.index(role))
            elif (label := _COUNT_HEADER.fullmatch(head[i])) and label[1] == role and (
                    re.fullmatch(_PEOPLE, raw.strip()) or "(명)" in head[i] and raw.strip().isdigit()):
                x, y = 0, len(raw.strip())
            else:
                continue
            offset = c.plain_span[0] + len(raw) - len(raw.lstrip())
            keys = set(name_cols + date_cols) - {i}
            conditions = []
            for j, note in enumerate(labels):
                if j in keys or j == i or j not in notes and not _CONTEXT_CHANGE.search(note):
                    continue
                scope = _NOTE_LIMIT.sub("", note)
                if (_identity(scope) - wanted or dates and _dates(scope) - dates
                        or row_years and set(_OPERATING_YEAR.findall(note)) - row_years):
                    continue
                if _count_note(note, role, raw.strip()[x:y], head[j]):
                    conditions.append(j)
            # The correction may negate the old number. Keep its physical
            # label and statement out of the affirmative matching index.
            refs = ()
            if conditions:
                j, *rest = conditions
                refs = (("column_note_label", table.rows[0].cells[j].quote_span),
                        ("column_note", row.cells[j].quote_span))
                keys.update(rest)
            yield row, _Choice(i, tuple(sorted(keys)), role,
                               unit="명", value=(x + offset, y + offset), weak="scope", notes=refs)


def _full_subject(query, labels):
    """A department or other qualifier elsewhere on the page cannot fill a missing label."""
    local = _text(" ".join(labels)).casefold()
    for token in re.findall(r"[가-힣A-Za-z0-9]+", query.casefold()):
        if token in local or re.fullmatch(
                r"몇|은|는|이|가|의|표(?:에서|의)?|무엇(?:인가요|이야)?|뭐(?:야|예요)?|알려(?:줘|주세요)", token):
            continue
        stem = re.sub(r"(?:에서|에는|인가요|인지|은|는|의|가|를|을|한)$", "", token)
        if not stem or stem not in local:
            return False
    return True


def _course_rows(query, table, head, field):
    codes = [i for i, h in enumerate(head) if _COURSE_ID.fullmatch(h)]
    labels = [i for i, h in enumerate(head) if _COURSE_NAME.search(h)]
    terms = [i for i, h in enumerate(head) if h in {"학년", "학기", "학년도", "개설학과", "학과", "소속학과"}]
    notes = [i for i, h in enumerate(head) if _NOTE_COLUMN.fullmatch(h)]
    target = [i for i, h in enumerate(head) if h.replace(" ", "") == field]
    if len(target) != 1 or len(codes) != 1 or not labels:
        return
    wanted = {s.replace(" ", "") for s in _TERM.findall(query)}
    identifiers = set(_CODE.findall(query.upper()))
    departments = re.findall(r"(?<!\w)([가-힣]{1,24}학과)(?:의|에서|는|가)?(?!\w)", query)
    for row in table.rows[1:]:
        values = [_text(c.text) for c in row.cells]
        if not wanted.issubset({values[i].replace(" ", "") for i in terms}):
            continue
        code = values[codes[0]]
        if identifiers and {code.upper()} != identifiers:
            continue
        names = [i for i in labels if len(values[i]) >= 2 and _named(query, values[i])]
        if len(names) != 1 or not _CODE.fullmatch(code):
            continue
        col = target[0]
        if field == "학점" and not re.fullmatch(r"\d{1,2}(?:\.\d+)?(?: *학점)?", values[col]):
            continue
        conditions = [i for i in notes if values[i] not in ("", "-")]
        keys = tuple(sorted(set(terms + names + codes + conditions) - {col}))
        if keys and len(keys) <= 5:
            local = [table.caption.text if table.caption else "", head[col], values[col],
                     *(s for i in keys for s in (head[i], values[i]))]
            if any(not any(_named(text, department) for text in local) for department in departments):
                continue
            weak = "context" if conditions else None if _full_subject(query, local) else "scope"
            yield row, _Choice(col, keys, field, weak=weak)


def _summary_column(query, body, table, head):
    """A two-row summary can have a same-column condition repeated with its amount."""
    if len(table.rows) != 3:
        return
    _, row, notes = table.rows
    if _text(notes.cells[0].text) not in {"비고", "참고", "조건", "유의사항"}:
        return
    columns = [i for i, h in enumerate(head) if i and _SUMMARY.search(h) and _named(query, h)]
    if len(columns) != 1:
        return
    col, = columns
    value = _AMOUNT.fullmatch(_text(row.cells[col].text))
    note = _text(notes.cells[col].text)
    repeats = list(_AMOUNT.finditer(note))
    request = re.search(r"몇 *(학점|시간|점|명|건|회|권|원) *(이상|이하|미만|초과)?", query)
    if (not value or len(repeats) != 1 or repeats[0].groups() != value.groups()
            or not request or request[1] != value[2] or request[2] and request[2] != value[3]
            or _CONTEXT_CHANGE.search(note) or re.search(r"아니|않|없|미정", note)):
        return
    condition = re.fullmatch(r"(.{2,60}?) *(포함|제외) *(?:총|합계)? *", note[:repeats[0].start()])
    if not condition or condition[2] not in query or not _named(query, condition[1]):
        return
    start = table.span[0]
    titles = list(_PLAIN_HEADING.finditer(body, max(0, start - 700), start))
    if not titles or not _named(query, _text(titles[-1][1])):
        return
    title = titles[-1]
    heading = title.start(), title.end() - int(title[0].endswith("\r"))
    prefix = body[title.end():start]
    guide = prefix.strip()
    if (not guide or len(guide) > 240 or re.search(r"[\[\]\x60<>|#]|\n\s*\n|https?://", guide)
            or _CONTEXT_CHANGE.search(guide) or not all(c.plain_span for c in (notes.cells[0], notes.cells[col]))):
        return
    left = title.end() + len(prefix) - len(prefix.lstrip())
    refs = (("column_note_label", notes.cells[0].plain_span), ("column_note", notes.cells[col].plain_span))
    local = [title[1], guide, head[col], row.cells[col].text, note]
    yield row, _Choice(col, (0,), head[col], weak=None if _full_subject(query, local) else "scope",
                       heading=heading, guide=(left, left + len(guide)), notes=refs)


def _same_measure(query, text, table, row, choice):
    if choice.year:
        return (set(_CAPTION_YEAR.findall(text)) == {choice.year}
                and _named(text, row.cells[choice.keys[0]].text)
                and bool(re.search(r"(?<!\w)" + re.escape(choice.field), text)))
    if choice.value:
        return (_identity(query) == _identity(text) and set(_COUNT_FIELD.findall(text)) == {choice.field}
                and (not _dates(text) or _dates(query) == _dates(text)))
    if _TERM.search(text) and set(_TERM.findall(text)) != set(_TERM.findall(query)):
        return False
    return (choice.field in text and any(
        (_COURSE_NAME.search(_text(table.rows[0].cells[i].text))
         or _COURSE_ID.fullmatch(_text(table.rows[0].cells[i].text)))
        and _named(text, _text(row.cells[i].text)) for i in choice.keys
    ))


def _compatible_units(text, expected):
    """An unfamiliar counter is usable only as literally written on both sides."""
    if not expected:
        return True
    known = _unit(expected)
    for amount in _FIGURE.finditer(_text(text)):
        observed = amount["unit"]
        if observed and observed not in {expected, "년"} and (not known or _unit(observed) != known):
            return False
    return True


def _qualified_field(text, table, row, choice):
    """Preserve a modifier between the last axis and the metric in a local annotation."""
    from ._preserved_table import _axis_label

    if not choice.year or len(choice.keys) != 1 or not table.caption:
        return choice.field
    label = _axis_label(_text(row.cells[choice.keys[0]].text)).search(text)
    year = _CAPTION_YEAR.search(text)
    if not (label and year):
        return choice.field
    tail = _NOTE_MODIFIER.sub("", text[max(label.end(), year.end()):])
    modifier, field, _ = tail.partition(choice.field)
    if not field or not modifier.strip():
        return choice.field
    name = _text(modifier + field)
    return name if name in _EMPHASIS.sub(r"\2", _text(table.caption.text)) else None


def _evidence(query, body, sources, table, row, choice, prior):
    column = choice.column
    target = row.cells[column]
    literal = body[slice(*target.span)]
    if (not target.plain_span or target.header or not target.text.strip()
            or re.search(r"https?://|[\[\]\x60]", literal, re.I)
            or "<" in literal and not re.fullmatch(
                r"""<td(?:\s+(?:scope|class|id)=(?:"[\w -]+"|'[\w -]+'))*\s*>[^<>]*</td\s*>""", literal, re.I)):
        return TableEvidence(unresolved="structure")
    unit = table_unit_span(body, table.span[0])
    if ambiguous_table_context(body, *table.span, table.caption, unit):
        return TableEvidence(unresolved="context")
    reading = _Reading([_text(c.text) for c in row.cells], None, column, choice.keys, choice.field,
                       choice.heading, unit)
    marked = re.search(r"[※†‡]$", target.text)
    note = adjacent_note(body, table.span[1], len(body), measurement=choice.field if marked else "")
    note_span, adjacent = None, choice.guide
    if marked:
        subject = query + " " + _text(table.caption.text) if table.caption else query
        claim = _NoteClaim(subject, choice.year, _unit(choice.unit) if choice.unit else None)
        grid = [[_text(c.text) for c in r.cells] for r in table.rows]
        text = _text(body[slice(*note[0])]) if note else ""
        field = _qualified_field(text, table, row, choice)
        if (not note or not field or not _compatible_units(text, choice.unit)
                or not _record_note(claim, grid, reading._replace(field=field), text)):
            return TableEvidence(unresolved="footnote")
        note_span = note[0]
    elif following := adjacent_measurement_text(body, table.span[1]):
        span, complete = following
        text = _text(body[slice(*span)])
        alternative = (choice.year and (choice.year in _CAPTION_YEAR.findall(text) or choice.field in text)
                       and re.search(rf"{_NUMBER} *{re.escape(choice.unit)}", text))
        if choice.year and not complete and text.startswith(("※", "†", "‡")) and choice.field in text:
            return TableEvidence(unresolved="context")
        basis = choice.year and _basis_note(text, reading)
        if basis or alternative and text.startswith(("※", "†", "‡")) and _NOTE_BREAK.search(text):
            claim = _NoteClaim(query, choice.year, _unit(choice.unit))
            field = _qualified_field(text, table, row, choice)
            if not field:
                return TableEvidence(unresolved="context")
            grid = [[_text(c.text) for c in r.cells] for r in table.rows]
            same = _compatible_subject(claim, grid, reading._replace(field=field), text)
            if same is None or not complete:
                return TableEvidence(unresolved="context")
            if same and basis:
                adjacent = span
            if not same and not basis:
                return TableEvidence(unresolved="context")
        if not basis and (_CONTEXT_CHANGE.search(text) or note or alternative):
            if (complete and not adjacent and _qualified_field(text, table, row, choice)
                    and _compatible_units(text, choice.unit)
                    and _same_measure(query, text, table, row, choice)):
                adjacent = span
            elif note or choice.field in text and not choice.value:
                return TableEvidence(unresolved="context")
    if choice.assertion and not (_CHECK.search(query) or re.search(r"(?:인가요?|입니까)[?？.]?$", query)):
        # A claimed answer cannot select a row, and a corrected source
        # number must not be presented as support for its older value.
        observed = _NUMBER_CELL.fullmatch(_text(target.text))[1]
        qualifier = adjacent or note_span
        if qualifier and _CONTEXT_CHANGE.search(text := _text(body[slice(*qualifier)])):
            replacements = re.findall(rf"(?<![\w.,])({_NUMBER}) *{re.escape(choice.unit)}", text)
            if len(replacements) != 1:
                return TableEvidence(unresolved="matrix_scope")
            observed, = replacements
        # A request to read the table using a nominal search value may
        # return the actual countervalue as a weak lead. It never licenses
        # a stale number, an explicit assertion, or the other cells.
        table_search = (not qualifier and re.search(r"(?<!\w)표(?:를|가|에서)(?!\w)", query)
                        and not any(m["unit"] != "년" for m in _FIGURE.finditer(query))
                        and not re.search(r"확정|최종|만(?!\w)|입증|지지", query))
        if not table_search and (_decimal(choice.assertion) == _decimal(observed)) == bool(_REBUT.search(query)):
            return TableEvidence(unresolved="matrix_scope")
    if choice.year and re.search(r"(?<!\w)(?:최종|정정)(?!\w)", query) and not (note_span or adjacent):
        return TableEvidence(unresolved="matrix_scope")
    plain = [t.span for t in sources]
    location = _source_location(body, table, row, reading, plain, note=note_span, adjacent=adjacent)
    location["lookup_columns"] = [column, *choice.keys]
    for kind, span in choice.notes:
        if not span or span[0] >= span[1]:
            return TableEvidence(unresolved="matrix_scope")
        location[kind] = {"char_range": list(span), "text_sha256": sha256(body[slice(*span)].encode()).hexdigest()}
    if choice.value:
        location["value_char_range"] = list(choice.value)
        location["value_text_sha256"] = sha256(body[slice(*choice.value)].encode()).hexdigest()
    measurement = lookup_measurement(table.layout(), location)
    if not measurement:
        return TableEvidence(unresolved="structure")
    key = f"cell/{len(measurement.labels)}/{_record_key(measurement.labels)}"
    reason = prior.unresolved or choice.weak
    # A literal credit or identifier never overrides a caution on the
    # enclosing title. Keep the original wording available for review.
    titles = [_text(table.caption.text)] if table.caption else []
    nearby = list(_PLAIN_HEADING.finditer(body, max(0, table.span[0] - 700), table.span[0]))
    if nearby:
        titles.append(_text(nearby[-1][1]))
    if unit or any(_ambiguous_label(t) or _CONTEXT_CHANGE.search(t) or _CAUTION.search(t) for t in titles):
        reason = "context"
    if note_span or adjacent and not choice.guide:
        reason = "footnote" if note_span else "context"
    return TableEvidence(row_key=key, location=location, unresolved=reason)


def table_lookup(query, body, tables, prior):
    query = _SPELLED_YEAR.sub(_written_year, _text(query))
    if len(body) > 64_000 or _MULTI.search(query):
        return prior
    years = _CAPTION_YEAR.findall(query)
    roles = _COUNT_FIELD.findall(query)
    course = _COURSE_ID.search(query)
    if _SESSION.search(query) and roles and ("명" in query or "인원" in query):
        kind = "session"
    elif _SUMMARY.search(query) and re.search(r"포함|제외", query) and "몇" in query:
        kind = "summary"
    elif (course or "학점" in query) and re.search(r"몇|무엇|뭐|알려|어떻", query):
        kind = "course"
    elif len(years) == 1:
        kind = "annual"
    else:
        return prior
    if prior.row_key and (kind != "annual" or not _ADJACENT_YEARS.search(body)):
        return prior
    sources = _sources(body, tables)
    relevant = matrix = False
    found = []
    for table in sources:
        if not (head := _shape(table)):
            # A malformed year header cannot transfer its score to an
            # introduction. This signal alone never creates a reading.
            if kind == "annual" and not table.quoted and _ADJACENT_YEARS.search(body, *table.span):
                relevant = True
            continue
        if kind == "annual":
            actions = sum(bool(_ACTION_YEAR.fullmatch(h)) for h in head) >= 2
            metric = None
            if (len(head) >= 3 and not actions and all(_YEAR.fullmatch(h) for h in head[1:])
                    and any(_named(query, _text(r.cells[0].text)) for r in table.rows[1:])):
                metric = _matrix_title(body, table)
                relevant = True
            if not metric and (not actions or prior.row_key):
                continue
            matrix |= bool(metric)
            relevant = True
            if _PART_YEAR.search(query) or re.search(r"아닌|말고|대신|제외", query):
                continue
            matches = (_year_matrix(query, body, table, head, years[0], metric) if metric
                       else _dated_actions(query, table, head, years[0]))
        elif kind == "course":
            if not any(_COURSE_ID.fullmatch(h) for h in head):
                continue
            relevant = True
            matches = _course_rows(query, table, head, course[0].replace(" ", "") if course else "학점")
        elif kind == "summary":
            if not any(_SUMMARY.search(h) for h in head):
                continue
            relevant = True
            matches = _summary_column(query, body, table, head)
        else:
            if not any(re.search(r"모집|신청|대기|접수|예약|정원|인원", h) for h in head):
                continue
            relevant = True
            matches = _session_rows(query, body, table, head, roles[0]) if len(roles) == 1 else ()
        for row, choice in matches:
            if found:
                return TableEvidence(unresolved="matrix_scope" if matrix else "multiple")
            found.append((table, row, choice))
    if not found:
        if matrix:
            from .query_intent import _mask_ranges

            # Independent prose may state another subject's measurement.
            # It must survive as a lead without borrowing a table value.
            outside = _mask_ranges(body, [t.span for t in sources])
            if any(years[0] in line and re.search(r"\d", _CAPTION_YEAR.sub("", line))
                   for line in outside.splitlines() if not line.lstrip().startswith("#")):
                return TableEvidence(unresolved="scope")
            return TableEvidence(unresolved="matrix_scope")
        if prior.row_key:
            return prior
        if relevant or sources and kind == "session" and re.search(r"모집|정원|신청 *인원", body):
            return TableEvidence(unresolved=prior.unresolved or "scope")
        return prior
    evidence = _evidence(query, body, sources, *found[0], prior)
    if matrix and not evidence.row_key:
        return TableEvidence(unresolved="matrix_scope")
    return evidence
