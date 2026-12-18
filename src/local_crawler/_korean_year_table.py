"""Withhold only unambiguous conflicts in a single plain annual table."""

import re

from ._korean_institution import _CAUTION


_TABLE = re.compile(r"(?<!\w)표(?:의|를|에|에서|에는|에서는|로|상)?(?!\w)")
_OTHER_REQUEST = re.compile(
    r"상태|여부|사유|과정|오류|불일치|상반기|하반기|"
    r"(?:정정|수정)\s*전|환산|변환|계산|바꿔|바꾸|각각|그리고|또는|및|[,·/]|(?<!단위)[와과]\s"
)
_CONFIRMED = re.compile(r"확정(?:된|한)?\s*(?:값|수치|치|수량|숫자|인원|금액|건수)")
_YEAR_HEADER = re.compile(r"(?:(?:등록|집계|조사|기준|보고|수집|발생|회계) *)?(?:연도|년도)")
_YEAR_CELL = re.compile(r"([0-9]{4})(?: *년도?)?")
_STATUS = re.compile(r"(?:(?:처리|집계|검토|확정|자료|검증) *)?상태|(?:확정|유효) *여부")
_UNCONFIRMED = re.compile(r"무효(?: *처리)?|미 *확정|잠정(?:치)?|취소|철회|폐기|보류|(?:집계|정정|검토) *중")

# Compare the written scale for the same count unit. A different measure,
# an implied unit or a value with more than one spelling is inconclusive.
_UNIT = (
    r"(?:(?P<scale>(?:십|백|천)?(?:만|억|조)|십|백|천) *)?"
    r"(?P<unit>명|원|건|개|회|장|권|부|점|대|톤|가구|세대)"
)
_REQUESTED_UNIT = re.compile(rf"(?<!\w){_UNIT} *단위")
_FIELD = re.compile(rf"(?P<label>[가-힣 ]{{2,60}}?)(?: *\( *(?:단위 *[:：] *)?{_UNIT} *\))?")
_VALUE = re.compile(rf"[+−-]?(?:[0-9]+|[0-9]{{1,3}}(?:,[0-9]{{3}})+)(?:\.[0-9]+)?(?: *{_UNIT})?")


def _year_row(body, year):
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
    if re.search(r"(?m)^ *\||단위|(?<!\d)(?!(?:19|20)\d{2}년)\d", outside):
        return None

    def cells(row):
        return [body[slice(*cell["span"])].strip() for cell in row["cells"]]

    header = cells(table["rows"][0])
    if not 2 <= len(header) <= 4 or not _YEAR_HEADER.fullmatch(header[0]):
        return None
    found = None
    for row in table["rows"][1:]:
        values = cells(row)
        label = _YEAR_CELL.fullmatch(values[0])
        if not label:
            return None
        if label[1] == year:
            if found:
                return None
            found = header, values
    return found


def year_table_conflict(query: str, body: str) -> str | None:
    """Do not interpret general searches, comparisons or conversion requests."""
    if (len(query) > 500 or len(body) > 64_000 or "|" not in body or "<" in body
            or not _TABLE.search(query) or not ("인용" in query or "그대로" in query)
            or _CAUTION.search(query) or _UNCONFIRMED.search(query) or _OTHER_REQUEST.search(query)):
        return None
    confirmed = _CONFIRMED.search(query) and re.search(r"정정|수정", query)
    requested = _REQUESTED_UNIT.search(query)
    if not (confirmed or requested) or query.count("단위") > 1:
        return None

    from ._preserved_table import _axis_label
    from .query_intent import _single_year_label

    year = _single_year_label(query)
    if not year or len(re.findall(r"\d+", query)) != 1 or not (match := _year_row(body, year)):
        return None
    header, row = match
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
