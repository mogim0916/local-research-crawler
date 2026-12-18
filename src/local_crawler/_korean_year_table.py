"""Withhold only unambiguous conflicts in one plain year or item table."""

import re

from ._korean_institution import _CAUTION


_TABLE = re.compile(r"(?<!\w)표(?:의|를|에|에서|에는|에서는|로|상)?(?!\w)")
_OTHER_REQUEST = re.compile(
    r"상태|여부|사유|이유|\b왜\b|과정|오류|불일치|상반기|하반기|"
    r"(?:정정|수정)\s*전|환산|변환|계산|바꿔|바꾸|각각|그리고|또는|및|[,·/]|(?<!단위)(?<!연도)[와과]\s"
)
_CONFIRMED = re.compile(r"확정(?:된|한)?\s*(?:값|수치|치|수량|숫자|인원|금액|건수)")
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
    r"(?P<unit>명|원|건|개|회|장|권|부|점|대|톤|가구|세대)"
)
_REQUESTED_UNIT = re.compile(rf"(?<!\w){_UNIT} *단위")
_FIELD = re.compile(rf"(?P<label>[가-힣 ]{{2,60}}?)(?: *\( *(?:단위 *[:：] *)?{_UNIT} *\))?")
_NUMBER = r"[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?"
_VALUE = re.compile(rf"{_NUMBER}(?: *{_UNIT})?")
_OTHER_NUMBER = re.compile(r"(?<!\d)(?!(?:19|20)\d{2}년)\d")


def _single_table(body):
    from .scrape_fields import _pipe_tables

    if body.count("|") > 1024 or re.search(r"\r(?!\n)", body):
        return None
    omitted = []
    tables = list(_pipe_tables(body, omitted))
    if omitted or len(tables) != 1:
        return None
    table, = tables
    # Another table, a unit declaration or a possible replacement number in
    # prose makes a document-wide rejection unsafe. A year alone is not a value.
    outside = body[:table["start"]] + "\n" + body[table["end"]:]
    if re.search(r"(?m)^ *\||단위", outside) or _OTHER_NUMBER.search(outside):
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


_ITEM = re.compile(r"(?:항목|구분|지표|대상)(?:명)?")
_MEASURE = r"(?:[십백천만억조]{1,2} +)?[가-힣A-Za-z%]{1,10}"
_RESULT = re.compile(
    r"(?:(?:측정|집계|조사|관측|산출|기록)[ ·]*){0,2}(?:결과|값|치|량|수치|수량|실적|건수|합계)"
    rf"(?: *\( *(?:단위 *[:：] *)?({_MEASURE}) *\))?"
)
_LABEL = re.compile(r"(?:(\d{4}) *년도? *)?([가-힣][가-힣 ]{1,79})")
_ITEM_VALUE = re.compile(rf"{_NUMBER}(?: *({_MEASURE}))?")
_QUANTITY = re.compile(
    rf"(?<!\w)(?:(?:몇 *({_MEASURE}?)|얼마)"
    r"(?:야|이야|인가요|인가|인지|입니까|이에요|예요|이?었어|였어|였나요|이었나요)?"
    rf"|({_MEASURE}) *단위(?:로)?)(?!\w)"
)
_FINAL = re.compile(
    r"(?<!\w)(?:(?:정정|수정)(?:된|한)? *(?:(?:후|뒤)의? *)?)?"
    r"(?:최종|확정)(?:된)? *(?:값|수치|치|수량|숫자|인원|금액|건수)[이가은는을를]?(?!\w)"
)
_VOID = re.compile(r"(?:무효|취소|폐기|철회|미 *집계)(?: *처리)?(?:됨|입니다|되었습니다)?$")
_CAUSE = re.compile(r"^(?:중복 *(?:집계|등록|계산)|(?:단위|집계|측정|입력) *(?:표기 *)?오류)로 *")
_RESOLVED = re.compile(
    r"아니|아님|아닙|않|해제|번복|유효|확정|완료|반영|"
    r"(?:정정|수정) *(?:값|치|후|뒤)? *재?(?:공표|발표|공개|게시|적용)"
)


def _note_conflict(note, label, final):
    """A denial must apply to this row. A replacement value may itself be evidence."""
    if final and _UNCONFIRMED.fullmatch(note):
        return "table_status_mismatch"
    if _OTHER_NUMBER.search(note) or _RESOLVED.search(note):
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


def _item_request(query):
    quantities = list(_QUANTITY.finditer(query))
    final = _FINAL.search(query)
    if len(quantities) > 1 or not (quantities or final):
        return None
    # Match the entire subject before the quantity question. Neither an
    # instruction after it nor the requested unit identifies a row.
    prefix = query
    unit = None
    if quantities:
        quantity, = quantities
        prefix = query[:quantity.start()].strip()
        unit = quantity[1] or quantity[2]
    if final and (not quantities or final.end() == len(prefix)):
        prefix = query[:final.start()].strip()
    return re.split(r"(?<!\w)(?:자료|표)에서 +", prefix)[-1], unit, bool(final)


def _item_conflict(request, year, header, rows):
    field = _RESULT.fullmatch(header[1])
    if (not request or not _ITEM.fullmatch(header[0]) or not field
            or len(header) < 3 or header[2:-1] not in ([], ["단위"])
            or not (header[-1] == "비고" or _STATUS.fullmatch(header[-1]))):
        return None
    subject, token, final = request
    if year:
        if not (date := re.match(rf"{year} *년도? +", subject)):
            return None
        subject = subject[date.end():]
    bare = re.sub(r"(?<=[가-힣])(?:[은는의](?= )|[은는의이가을를]$)", "", subject)
    names = {subject.replace(" ", ""), bare.replace(" ", "")}
    matches = []
    for row in rows:
        label = _LABEL.fullmatch(row[0])
        if not label or re.search(r"정정|수정|확정", row[0]):
            return None
        if label[1] == year and label[2].replace(" ", "") in names:
            matches.append(row)
    if len(matches) != 1:
        return None
    label, cell, *units, note = matches[0]
    value = _ITEM_VALUE.fullmatch(cell)
    if not value or len(note) > 240:
        return None
    requested = _measure(token) if token else None
    scales = {_measure(text) for text in (field[1], value[1], *units) if text}
    if (token and not requested) or None in scales or len(scales) > 1:
        return None
    if requested and scales:
        observed, = scales
        if requested[0] != observed[0]:
            return None
        if requested != observed and note in {"", "확정"}:
            return "table_unit_mismatch"
    return _note_conflict(note, label, final)


def year_table_conflict(query: str, body: str) -> str | None:
    """Do not interpret general searches, comparisons or conversion requests."""
    if (len(query) > 500 or len(body) > 64_000 or "|" not in body or "<" in body
            or not _TABLE.search(query) or not ("인용" in query or "그대로" in query)
            or _CAUTION.search(query) or _UNCONFIRMED.search(query) or _OTHER_REQUEST.search(query)):
        return None
    confirmed = _CONFIRMED.search(query) and re.search(r"정정|수정", query)
    requested = _REQUESTED_UNIT.search(query)
    item = _item_request(query)
    if not (confirmed or requested or item) or query.count("단위") > 1:
        return None

    from ._preserved_table import _axis_label
    from .query_intent import _single_year_label

    year = _single_year_label(query)
    if len(re.findall(r"\d+", query)) != (1 if year else 0) or not (table := _single_table(body)):
        return None
    header, rows = table
    if not _YEAR_HEADER.fullmatch(header[0]):
        return _item_conflict(item, year, header, rows)
    if not (confirmed or requested) or not year or not (row := _year_row(rows, year)):
        return None
    field = _FIELD.fullmatch(header[1])
    value = _VALUE.fullmatch(row[1])
    if (not field or not value or _CONFIRMED.fullmatch(field["label"])
            or not _axis_label(field["label"]).search(query)):
        return None

    status = unit = None
    for name, text in zip(header[2:], row[2:], strict=True):
        if status is None and _STATUS.fullmatch(name):
            status = text
        elif unit is None and name == "단위":
            unit = re.fullmatch(_UNIT, text)
            if not unit:
                return None
        else:
            return None
    units = {(m["unit"], m["scale"]) for m in (field, value, unit) if m and m["unit"]}
    if len(units) > 1:
        return None
    if status is not None and status != "확정":
        if not _UNCONFIRMED.fullmatch(status):
            return None
        if confirmed:
            return "table_status_mismatch"
    if requested and units:
        observed, scale = units.pop()
        if requested["unit"] == observed and requested["scale"] != scale:
            return "table_unit_mismatch"
    return None
