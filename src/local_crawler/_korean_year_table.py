"""Withhold only unambiguous conflicts in one rectangular year or item table."""

from decimal import Decimal
import re
from typing import NamedTuple

from ._korean_institution import _CAUTION


_TABLE = re.compile(r"(?<!\w)표(?:의|를|에|에서|에는|에서는|로|상)?(?!\w)")
_OTHER_REQUEST = re.compile(
    r"상태|여부|사유|이유|\b왜\b|과정|오류|불일치|상반기|하반기|"
    r"확인|진위|반례|는지|맞[나아]|[됐혔왔]나|되었나|(?:정정|수정)\s*이?전|환산|변환|계산|바꿔|바꾸|"
    r"각각|그리고|또는|및|[,·/]|(?<!단위)(?<!연도)[와과]\s(?! *비고(?:를)?(?!\w))"
)
_AMOUNT = r"(?:값|수치|치|수량|숫자|인원|금액|건수)"
_YEAR_HEADER = re.compile(r"(?:(?:등록|집계|조사|기준|보고|수집|발생|회계) *)?(?:연도|년도)")
_YEAR_CELL = re.compile(r"([0-9]{4})(?: *년도?)?")
_STATUS = re.compile(r"(?:(?:처리|집계|검토|확정|자료|검증) *)?상태|(?:확정|유효) *여부")
_UNCONFIRMED = re.compile(
    r"무효(?: *처리)?|미 *(?:확정|집계)|잠정(?:치)?|취소|철회|폐기|보류|(?:집계|정정|검토) *중"
)

# Compare the written scale for the same count unit. A different measure,
# an implied unit or a value with more than one spelling is inconclusive.
_UNIT = (
    r"(?:(?P<scale>(?:십|백|천)?(?:만|억|조)|십|백|천) *)?"
    r"(?P<unit>명|원|건|개|회|장|권|부|점|대|톤|가구|세대|마리|그루)"
)
_MEASURE = r"(?:[십백천만억조]{1,2} +)?[가-힣A-Za-z%]{1,10}"
_FIELD = re.compile(rf"([가-힣 ·]{{2,60}}?)(?: *\( *(?:단위 *[:：] *)?({_MEASURE}) *\))?")
_NUMBER = r"[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?"
_VALUE = re.compile(rf"(?P<number>{_NUMBER})(?: *(?P<unit>{_MEASURE}))?")
_OTHER_NUMBER = re.compile(r"(?<!\d)(?!(?:19|20)\d{2}년)\d")


def _other_evidence(outside):
    # Another table, a unit declaration or a possible replacement number in
    # prose makes a document-wide rejection unsafe. A year alone is not a value.
    return re.search(r"(?m)^ *\||단위|<", outside) or _OTHER_NUMBER.search(outside)


def _html_table(body, tables):
    from .query_intent import _parsed_tables

    if tables is None:
        tables = _parsed_tables(body)
    if not tables or len(tables) != 1:
        return None
    table, = tables
    if table.withheld or table.quoted or not 2 <= len(table.rows) <= 256:
        return None
    start, end = table.span
    caption = table.caption.text if table.caption else ""
    if _other_evidence("\n".join((body[:start], caption, body[end:]))):
        return None
    # Only project a plain rectangular grid. Explicit header references and
    # merged cells require their full layout, not positional interpretation.
    width = len(table.rows[0].cells)
    if not 2 <= width <= 4:
        return None
    rows = []
    for i, row in enumerate(table.rows):
        if len(row.cells) != width or row.header != (i == 0) or row.group[0] == "tfoot":
            return None
        for j, cell in enumerate(row.cells):
            if (not cell.quote_span or cell.rowspan != 1 or cell.colspan != 1 or cell.headers is not None
                    or (i and j and cell.header and cell.scope != "row")
                    or cell.scope not in ("", "row" if i else "col")):
                return None
        rows.append([cell.text for cell in row.cells])
    return rows[0], rows[1:]


def _single_table(body, tables):
    from .scrape_fields import _pipe_tables

    if tables or "<" in body:
        return _html_table(body, tables)
    if body.count("|") > 1024 or re.search(r"\r(?!\n)", body):
        return None
    omitted = []
    tables = list(_pipe_tables(body, omitted))
    if omitted or len(tables) != 1:
        return None
    table, = tables
    outside = body[:table["start"]] + "\n" + body[table["end"]:]
    if _other_evidence(outside):
        return None

    def cells(row):
        return [body[slice(*cell["span"])].strip() for cell in row["cells"]]

    header = cells(table["rows"][0])
    if not 2 <= len(header) <= 4:
        return None
    return header, [cells(row) for row in table["rows"][1:]]


def _year_row(rows, year):
    found = None
    for values in rows:
        label = _YEAR_CELL.fullmatch(values[0])
        if not label:
            return None
        if label[1] == year:
            if found:
                return None
            found = values
    return found


_ITEM = re.compile(r"(?:항목|구분|지표|대상|강좌|과목|강의|행사|프로그램)(?:명)?")
_RESULT = re.compile(
    r"(?:(?:측정|집계|조사|관측|산출|기록)[ ·]*){0,2}(?:결과|값|치|량|수치|수량|실적|건수|합계)"
)
_LABEL = re.compile(r"(?:(\d{4}) *년도? *)?([가-힣][가-힣 ]{1,79})")
_QUANTITY = re.compile(
    rf"(?<!\w)(?:(?:몇 *({_MEASURE}?)|얼마)"
    r"(?:야|이야|인가요|인가|인지|입니까|이에요|예요|이?었어|였어|였나요|이었나요)?"
    rf"|({_MEASURE}) *단위(?:로)?)(?!\w)"
)
_FINAL = re.compile(
    r"(?<!\w)(?:(?:정정|수정)(?:된|한)? *(?:(?:후|뒤)의? *)?)?"
    rf"(?:최종|확정)(?:된|한)? *{_AMOUNT}(?:[이가은는을를]|으?로)?(?!\w)"
)
_CLAIM = re.compile(
    r"(?:비고(?:란)?에 +)?(?:(?P<action>[가-힣]{2,10}) *)?"
    r"(?P<status>유효|확정)(?:(?:이?라고|으?로) *(?:적힌|기재된|표시된|기록된|나온)|한|된)"
)
_DISCARDED = re.compile(
    rf"(?:(?:정정|수정) *이?전의? *)?(?:폐기|무효|취소|철회)(?:된)? *{_AMOUNT}"
)
_VOID = re.compile(r"(?:무효|취소|폐기|철회|미 *집계)(?: *처리)?(?:됨|입니다|되었습니다)?$")
_CAUSE = re.compile(r"^(?:중복 *(?:집계|등록|계산)|(?:단위|집계|측정|입력) *(?:표기 *)?오류)로 *")
_RESOLVED = re.compile(
    r"아니|아님|아닙|않|해제|번복|유효|확정|완료|반영|"
    r"(?:정정|수정) *(?:값|치|후|뒤)? *재?(?:공표|발표|공개|게시|적용)"
)


def _note_conflict(note, label, final, claim):
    """A denial must apply to this row. A replacement value may itself be evidence."""
    if claim:
        # Cancellation of registration does not contradict a confirmed event.
        action = claim["action"] or ""
        if not note.startswith(action):
            return None
        note = note[len(action):].strip()
        if claim["status"] == "유효":
            # A valid observation can still be provisional.
            return "table_status_mismatch" if _VOID.fullmatch(note) else None
    if (claim or final) and (_UNCONFIRMED.fullmatch(note) or _DISCARDED.fullmatch(note)):
        return "table_status_mismatch"
    if claim or _OTHER_NUMBER.search(note) or _RESOLVED.search(note):
        return None
    for clause in re.split(r"[.。;]", note):
        clause = _CAUSE.sub("", clause.strip())
        if error := re.fullmatch(r"(단위|연도|년도) *(?:표기 *)?(?:오류|오기|정정 *대상)", clause):
            if error[1] == "단위":
                return "table_unit_mismatch"
            if label[0].isdigit():
                return "table_status_mismatch"
        if not (status := _VOID.search(clause)):
            continue
        # A correction may explicitly name a different year or part of the label.
        subject = re.split(r"(?:되어|이며) +", clause[:status.start()].strip())[-1]
        subject = re.sub(r"(?:기록|자료|실적|수치|값|결과)?[은는이가]$", "", subject).strip()
        if subject in {"", "해당"} or re.search(r"(?<!\w)" + re.escape(subject) + r"(?!\w)", label):
            return "table_status_mismatch"
    return None


def _measure(token):
    from ._table_focus import _UNIT_NAMES

    if count := re.fullmatch(_UNIT, token):
        return count["unit"], count["scale"]
    symbol = _UNIT_NAMES.get(token, token)
    for family in (("mm", "cm", "m", "km"), ("g", "kg"), ("mL", "L"), ("ms", "s", "min", "h")):
        if symbol in family:
            return family, symbol
    return (symbol, None) if symbol in _UNIT_NAMES.values() else None


class _Request(NamedTuple):
    subject: str
    unit: str | None = None
    final: bool = False
    conditional: bool = False


def _request(query):
    quantities = list(_QUANTITY.finditer(query))
    final = _FINAL.search(query)
    if len(quantities) > 1:
        return None
    if not (quantities or final):
        # For a stated condition the row and field may be on opposite sides
        # of "표에서". Keep both and check the remaining predicate after binding.
        if not _CLAIM.search(query):
            return None
        text = re.split(r"(?<!\w)(?:그대로|인용)", query, maxsplit=1)[0]
        text = re.split(r"(?<!\w)자료에서 +", text)[-1]
        subject = re.sub(r"(?<!\w)(?:비고|구간)[을를]? *$", "", _TABLE.sub(" ", text))
        return _Request(subject.strip(), conditional=True)
    # Instructions after the quantity question cannot identify a row.
    prefix = query
    unit = None
    if quantities:
        quantity, = quantities
        prefix = query[:quantity.start()].strip()
        unit = quantity[1] or quantity[2]
    if final and (not quantities or final.end() == len(prefix)):
        prefix = query[:final.start()].strip()
    subject = re.split(r"(?<!\w)(?:자료|표)에서 +", prefix)[-1]
    return _Request(subject, unit, final=bool(final))


def _select_row(request, year, field, header, rows):
    """Return one row and the condition left after accounting for both axes."""
    from ._preserved_table import _axis_label
    from ._table_focus import _KEY

    subject = request.subject
    annual = _YEAR_HEADER.fullmatch(header[0])
    if year:
        if not (date := re.match(rf"{year} *년도? +", subject)):
            return None
        subject = subject[date.end():]
    # Generic result columns leave the entire measurement in the row label.
    # A named column must account for its own words, separate from that label.
    if annual or request.conditional or not _RESULT.fullmatch(field):
        if _FINAL.fullmatch(field) or len(field.replace(" ", "")) < 2:
            return None
        subject, count = _axis_label(field).subn(" ", subject)
        if count != 1:
            return None
        subject = subject.strip()
    if annual:
        row = _year_row(rows, year)
        return (row, subject) if row else None
    if not (_ITEM.fullmatch(header[0]) or _KEY.fullmatch(header[0])):
        return None
    bare = re.sub(r"(?<=[가-힣])(?:[은는의](?= )|[은는의이가을를]$)", "", subject)
    names = {subject.replace(" ", ""), bare.replace(" ", "")}
    matches = []
    for row in rows:
        label = _LABEL.fullmatch(row[0])
        if not label or re.search(r"정정|수정|확정", row[0]):
            return None
        if label[1] != year:
            continue
        if request.conditional:
            rest, count = _axis_label(label[2]).subn(" ", subject)
            if count > 1:
                return None
            if count:
                rest = re.sub(r"(?<!\w)(?:조사|측정|집계|관측) *$", "", rest)
                matches.append((row, rest.strip()))
        elif label[2].replace(" ", "") in names:
            matches.append((row, ""))
    return matches[0] if len(matches) == 1 else None


def _row_conflict(request, header, row, field_unit, claim):
    value = _VALUE.fullmatch(row[1])
    if not value:
        return None
    note = unit = None
    for name, text in zip(header[2:], row[2:], strict=True):
        if note is None and (name == "비고" or _STATUS.fullmatch(name)) and len(text) <= 240:
            note = text
        elif unit is None and name == "단위" and text:
            unit = text
        else:
            return None

    requested = _measure(request.unit) if request.unit else None
    scales = {_measure(text) for text in (field_unit, value["unit"], unit) if text}
    if (request.unit and not requested) or None in scales or len(scales) > 1:
        return None
    if requested and scales:
        observed, = scales
        if requested[0] != observed[0]:
            return None
        # Free-form notes could contain a correction or an alternative scale.
        plain = not note or note in {"확정", "유효", "결산", "예산", "집계", "합계"} or _UNCONFIRMED.fullmatch(note)
        if requested != observed and plain:
            return "table_unit_mismatch"
    return _note_conflict(note, row[0], request.final, claim) if note else None


_ROW = re.compile(r"(?<!\w)(?:행|(?:실적|집계|통계)표)(?:을|를|의|에|에서|이|은)?(?!\w)")
_CLASSIFIED = re.compile(
    r"(?<!\w)(\d{4}) *년도?(?:의|에는?)? +([가-힣][가-힣 ]{1,79}?) +"
    rf"(확정|정정|수정|최종)(?:된|한)? *(?:{_AMOUNT}|실적|결과)(?:[이가은는을를])? +"
)
_EXPECTED = re.compile(
    rf"({_NUMBER}) *({_MEASURE}?)(?:"
    r"이?라면|이?면|일 +(?:때|경우)|(?:인|이?라는) +(?:행|표|줄)"
    r"|(?:으?로|이?라고) +(?:적힌|기재된|표시된|나온|기록된|"
    r"(?:적혀|나와|쓰여|(?:기재|표시|기록)(?:되어|돼)) +있(?:으면|어[?？] +맞으면)))"
)


def _decimal(text):
    return Decimal(text.replace(",", "").replace("−", "-"))


def _classified_request(query):
    from .query_intent import _single_year_label

    if not (request := _CLASSIFIED.search(query)):
        return None
    year, item, status = request.groups()
    amount = _EXPECTED.match(query, request.end())
    quantity = amount or _QUANTITY.match(query, request.end())
    if not quantity:
        return None
    # Ignore only the bound quantity (which can contain a comma or resemble
    # a year). A second amount, another year or a counterexample is ambiguous.
    rest = query[:quantity.start()] + " " + query[quantity.end():]
    if (_single_year_label(rest.replace("단위까지", "단위")) != year
            or len(re.findall(r"\d+", rest)) != 1 or _QUANTITY.search(rest)
            or _OTHER_REQUEST.search(rest) or re.search(r"틀리|틀린|다르|반대|잘못|아닐", rest)):
        return None
    unit = amount[2] if amount else quantity[1] or quantity[2]
    requested = _measure(unit) if unit else None
    if unit and not requested:
        return None
    return year, item.replace(" ", ""), status, requested, _decimal(amount[1]) if amount else None


def _classified_columns(header):
    from ._table_focus import _KEY

    years = [i for i, name in enumerate(header) if _YEAR_HEADER.fullmatch(name)]
    states = [i for i, name in enumerate(header) if _STATUS.fullmatch(name)
              or re.fullmatch(r"(?:집계|자료|결과|발표|처리) *구분", name)]
    if not states:
        states = [i for i, name in enumerate(header) if name == "구분"]
    values = []
    for i, name in enumerate(header):
        field = _FIELD.fullmatch(name)
        title = field[1] if field else name
        if _RESULT.fullmatch(title) or re.fullmatch(_AMOUNT, title):
            values.append((i, field[2] if field else None))
    if len(years) != 1 or len(states) != 1 or len(values) != 1:
        return None
    result, unit = values[0]
    label, = set(range(4)) - {years[0], states[0], result}
    name = header[label]
    if _ITEM.fullmatch(name) or _KEY.fullmatch(name) or re.fullmatch(r"(?:사업|활동|종목)(?:명)?", name):
        return years[0], label, states[0], result, unit


def _classified_conflict(query, header, rows):
    """Bind a conditional quotation to explicitly named columns, in any order."""
    if len(header) != 4 or not (request := _classified_request(query)):
        return None
    if not (columns := _classified_columns(header)):
        return None
    year, item, status, wanted, amount = request
    annual, label, state, result, field_unit = columns

    named = set()
    dated = False
    matching = []
    for row in rows:
        date = _YEAR_CELL.fullmatch(row[annual])
        name = _LABEL.fullmatch(row[label])
        if not date or not name or name[1]:
            return None
        key = name[2].replace(" ", "")
        if key not in (item, item.removesuffix("의")):
            continue
        # A free-form note can itself supply a correction to the year or value.
        observed = row[state]
        value = _VALUE.fullmatch(row[result])
        # Do not turn a possible synonym such as 최종 into a denial of 확정.
        if not value or (observed != status and not _UNCONFIRMED.fullmatch(observed)
                         and {observed, status} != {"정정", "확정"}):
            return None
        scales = {_measure(text) for text in (field_unit, value["unit"]) if text}
        if len(scales) != 1 or None in scales:
            return None
        named.add(key)
        if date[1] == year:
            dated = True
            if observed == status:
                scale, = scales
                matching.append((value["number"], scale))
    if len(named) != 1:
        return None
    if not dated:
        return "table_row_mismatch"
    if not matching:
        return "table_status_mismatch"
    if len(matching) != 1:
        return None
    number, unit = matching[0]
    if wanted and unit != wanted:
        return "table_unit_mismatch"
    if amount is not None and _decimal(number) != amount:
        return "table_value_mismatch"
    return None


def year_table_conflict(query: str, body: str, *, tables=None) -> str | None:
    """Do not interpret general searches, comparisons or conversion requests."""
    if (len(query) > 500 or len(body) > 64_000 or not ("|" in body or "<" in body)
            or not (_TABLE.search(query) or _ROW.search(query)) or not ("인용" in query or "그대로" in query)
            or _CAUTION.search(query) or _UNCONFIRMED.search(query) or query.count("단위") > 1):
        return None
    if not (table := _single_table(body, tables)):
        return None
    header, rows = table
    if reason := _classified_conflict(query, header, rows):
        return reason
    if not _TABLE.search(query) or _OTHER_REQUEST.search(query) or not (request := _request(query)):
        return None

    from .query_intent import _single_year_label

    year = _single_year_label(query)
    if len(re.findall(r"\d+", query)) != (1 if year else 0):
        return None
    field = _FIELD.fullmatch(header[1])
    if not field or not (match := _select_row(request, year, field[1], header, rows)):
        return None
    row, rest = match
    claim = _CLAIM.fullmatch(rest)
    if request.conditional:
        if not claim or ("비고" in query and "비고" not in header[2:]):
            return None
    elif rest:
        return None
    return _row_conflict(request, header, row, field[2], claim)
