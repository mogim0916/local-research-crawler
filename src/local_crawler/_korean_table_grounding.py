"""Keep a lexical hit on a Korean quantity tied to the row that states it."""

from hashlib import sha256
import re
from typing import NamedTuple
from unicodedata import normalize

from ._korean_claim import EVENT_CHECK, QUOTE, _OPEN
from ._korean_institution import _CAUTION, conflicting_publisher
from ._korean_year_table import (
    _CONDITIONAL, _DECLARED_STATUS, _DISPUTE, _FIELD, _ITEM, _MEASURE, _NUMBER, _ROW, _STATUS, _TABLE, _VALUE,
    _WIDE_SUMMARY_HEAD_RE, _YEAR_CELL, _YEAR_HEADER, _decimal, _iter_plain_tables, _measure,
    _norm_ws, _plain_grid, _unit_key, TableEvidence,
)


# A package does not specify the number of individual objects in it.
_PACKAGES = frozenset({"상자", "박스", "묶음", "포대", "봉지", "세트", "팩"})
_INDIVIDUAL = frozenset({"장", "권", "개", "점", "부"})
_BOUND = re.compile(r" *(이상|이하|미만|초과)$")
_INTERVAL = rf"(?:{_NUMBER} *(?:{_MEASURE})? *(?:\\?~|∼|～|–|-) *)?"
_FIGURE = re.compile(
    rf"(?<![\w.,+−±~-])(?P<start>{_INTERVAL})(?P<margin>± *)?(?P<number>{_NUMBER}) *(?P<unit>{_MEASURE}?)"
    r"(?: *(?P<bound>이상|이하|초과|미만))?"
    r"(?:(?:이?라|(?:이었|였)다)[는고]|인|이?면|으?로"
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
_UNIT_LABEL = re.compile(rf"단위 *[:：] *({_MEASURE})(?= *[)\]】]|$)")
_CAPTION_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2}) *년도?")
_GENERIC = re.compile(r"수량|인원|실적|결과|값|수치|건수|금액")
_SCOPE = re.compile(r"비고|조건|구분|분기|반기|세대|구간|기간|분류|등급|성별|연령대|자료명?|대상|지역|유형|단계")


class _Claim(NamedTuple):
    subject: str
    year: str | None
    number: str
    unit: tuple
    bound: str | None
    action: str
    source: str
    status: str | None
    start: str | None
    margin: bool


def _unit(text):
    text = text.strip()
    if text in _PACKAGES or text == "%p":
        return text, None
    if measure := _measure(text):
        return _unit_key(measure)


def _range_start(m):
    if m["start"]:
        return _VALUE.fullmatch(m["start"].rstrip(" ~\\∼～–-"))


def _claim(query):
    from .query_intent import _YEAR_LABEL

    if (len(query) > 500 or not re.search(r"\d", query)
            or not (QUOTE.search(query) or re.search(r"근거|입증|뒷받침", query))
            or _CAUTION.search(query) or EVENT_CHECK.search(query) or _DISPUTE.search(query)
            or _OPEN.search(query) or re.search(r"환산|계산|변환|달라도|상관없이", query)):
        return None
    amounts = [m for m in _FIGURE.finditer(query) if m["unit"] != "년"]
    if len(amounts) != 1 or not (unit := _unit(amounts[0]["unit"])):
        return None
    m, = amounts
    rest = query[:m.start()] + " " + query[m.end():]
    dates = list(_YEAR_LABEL.finditer(rest))
    if len(dates) > 1 or re.search(r"\d", re.sub(
            r"(?<!\w)\d{1,3}(?:대|분기|세|인당)(?!\w)", " ", _YEAR_LABEL.sub(" ", rest))):
        return None
    subject = _norm_ws(_YEAR_LABEL.sub(" ", query[:m.start()]))
    org = _SOURCE.match(subject)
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
    start = _range_start(m)
    if start and start["unit"] and _unit(start["unit"]) != unit:
        return None
    action = (m["action"] or "").removesuffix("했")
    return _Claim(subject, dates[0]["year"] if dates else None, m["number"], unit, m["bound"],
                  action, org["name"] if org else "", statuses[0] if statuses else None,
                  start["number"] if start else None, bool(m["margin"]))


def _matches_subject(claim, year_kind, field, labels):
    from ._preserved_table import _axis_label

    # Consume complete names, not fragments of a different population. A
    # subject, period or condition left over on either side stays unresolved.
    remaining = claim.subject
    for name in sorted(labels, key=len, reverse=True):
        if (not name or len(name) > 80 or not re.fullmatch(r"[\w ]+", name)
                or name.replace(" ", "") not in remaining.replace(" ", "")):
            return False
        remaining, n = _axis_label(name).subn(" ", remaining)
        if n != 1:
            return False
    remaining = _norm_ws(remaining)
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
        remaining, n = _axis_label(field).subn(" ", remaining)
        if n != 1:
            return False
    return not remaining.strip() or bool(field and re.fullmatch(r"(?:값|수치)[이가]?", remaining.strip()))


class _Reading(NamedTuple):
    row: list[str]
    result: str | None


def _compare(claim, text, units):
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
    if actual != claim.unit:
        if (actual[0] in _PACKAGES and claim.unit[0] in _INDIVIDUAL
                or actual[0] in _INDIVIDUAL and claim.unit[0] in _PACKAGES):
            return "packaging"
        return "unit"
    if _decimal(value["number"]) != _decimal(claim.number):
        return "value"
    return None


def _read_grid(claim, grid, caption="", unit_line=""):
    """Resolve a date down a column or across a header, never in both places."""
    header, *rows = grid
    if not rows or len(header) > 32 or len(set(header)) != len(header) or not all(header):
        return
    dates = [i for i, h in enumerate(header) if _YEAR_HEADER.fullmatch(h)
             or re.fullmatch(r"[가-힣]{2,12} *연도", h)]
    years = {i: m for i, h in enumerate(header) if (m := _YEAR_FIELD.fullmatch(h))}
    caption_years = set(_CAPTION_YEAR.findall(caption))
    if (len(dates) > 1 or (dates and years) or bool(claim.year) != bool(dates or years or caption_years)
            or caption_years and caption_years != {claim.year}):
        return
    if dates and any(claim.year in r[dates[0]] and not _YEAR_CELL.fullmatch(r[dates[0]]) for r in rows):
        return
    year_kind = ""
    if dates and not _YEAR_HEADER.fullmatch(header[dates[0]]):
        year_kind = header[dates[0]].removesuffix("연도").strip()
    if year_kind and not claim.action:
        return
    unit = header.index("단위") if "단위" in header else None
    labels, values = [], {}
    for i, title in enumerate(header):
        if i in dates or i == unit:
            continue
        if i in years:
            if years[i][1] == claim.year:
                values[i] = ("", years[i][2])
        elif (_ITEM.fullmatch(title) or _SCOPE.fullmatch(title) or _STATUS.fullmatch(title)
              or all(not re.search(r"\d", row[i]) for row in rows)):
            labels.append(i)
        elif named := _FIELD.fullmatch(title):
            values[i] = (named[1], named[2])
    shared_units = _UNIT_LABEL.findall(caption) + _UNIT_LABEL.findall(unit_line)
    if (unit is not None or shared_units) and len(values) != 1:
        return
    for row in rows:
        if dates:
            year = _YEAR_CELL.fullmatch(row[dates[0]])
            if not year or year[1] != claim.year:
                continue
        statuses = [i for i in labels if _STATUS.fullmatch(header[i])
                    or re.search(r"(?:구분|단계|비고)$", header[i])
                    and row[i] in {"", "확정", "확정치", "유효", "잠정", "잠정치", "최종"}]
        if claim.status:
            if len(statuses) != 1 or row[statuses[0]].removesuffix("치") != claim.status:
                continue
        elif any(row[i] not in {"", "확정", "확정치", "유효"} for i in statuses):
            continue
        names = [row[i] for i in labels if i not in statuses]
        for col, (field, field_unit) in values.items():
            if _matches_subject(claim, year_kind, field, names):
                units = (field_unit, row[unit] if unit is not None else None, *shared_units)
                yield _Reading(row, _compare(claim, row[col], units))


def _readings(claim, text, tables):
    for start, end, caption, grid in tables:
        # A free-standing unit declaration must immediately precede this
        # table. Do not look through a paragraph or another table.
        line = text[max(0, start - 96):start].rstrip().rpartition("\n")[2].strip()
        unit_line = line if re.match(r"[(\[【]? *단위 *[:：]", line) else ""
        for reading in _read_grid(claim, grid, caption, unit_line):
            yield start, end, reading


def row_key(text):
    """Fingerprint only the normalized row index used for section matching."""
    return sha256(_norm_ws(normalize("NFC", text).casefold()).encode()).hexdigest()


def _record_key(row):
    return row_key("\n\x00\n".join(v for v in row if v))


def contains_record(query, text, key):
    """Recheck a selected excerpt, including the header of a whole table."""
    if "\x00" in text:
        return row_key(text) == key
    if not ("|" in text or "<" in text) or not (claim := _claim(query)):
        return False
    plain, _ = _iter_plain_tables(text)
    return any(r.result is None and _record_key(r.row) == key for _, _, r in _readings(claim, text, plain))


def asks_for_annual_record(query):
    return bool((claim := _claim(query)) and claim.year)


def has_bound_row(query, table):
    """A complete rectangular record carries its own dimensions and conditions."""
    if not (claim := _claim(query)) or not (grid := _plain_grid(table)):
        return False
    readings = list(_read_grid(claim, grid, table.caption.text if table.caption else ""))
    return len(readings) == 1 and readings[0].result is None


def _context_unclear(claim, labels, outside):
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
    if re.search(r"\d", outside.replace(claim.year, "") if claim.year else outside):
        return False
    keys = {word[:2] for word in claim.subject.split() if len(word) >= 2}
    return any(key in cell for _, _, _, grid in plain for row in grid for cell in row for key in keys)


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


def quantity_evidence(query, body, tables, title):
    """Do not turn an incomplete table match into a contradiction or a positive."""
    from .query_intent import _mask_ranges

    if not (claim := _claim(_norm_ws(normalize("NFC", query)))):
        return TableEvidence()
    literal = _TABLE.search(query) or _ROW.search(query)
    plain, omitted = _iter_plain_tables(body, tables)
    if not plain:
        if _TABLE.search(query):
            return TableEvidence(unresolved="structure")
        return TableEvidence()
    outside = _mask_ranges(body, sorted((start, end) for start, end, _, _ in plain))
    if not literal and not _possibly_table_only(claim, outside, plain):
        return TableEvidence()
    captions = "\n".join(caption for _, _, caption, _ in plain)
    labels = captions + "\n" + "\n".join(s for s in outside.splitlines() if s.lstrip().startswith("#"))
    if omitted or _context_unclear(claim, labels, captions + "\n" + outside):
        return TableEvidence(unresolved="context")
    readings = list(_readings(claim, body, plain))
    if len(readings) != 1:
        return TableEvidence(unresolved="multiple" if readings else "scope")
    start, end, reading = readings[0]
    # Only a unique, plain record with no alternative quantity can establish
    # a literal packaging mismatch. It says nothing about how many items fit.
    if (reading.result == "packaging" and len(plain) == 1 and claim.year
            and not (claim.bound or claim.start or claim.margin)
            and QUOTE.search(query) and literal and (claim.source in outside or claim.source in title)
            and _single_package_measure(plain[0][3], reading.row)
            and not re.search(r"[\d|<>]|예시|환산|단위 *[:：당]|상자당|묶음당", outside + captions)):
        return TableEvidence(conflict="table_unit_mismatch")
    if reading.result:
        return TableEvidence(unresolved=reading.result)
    if end - start > 500 or literal and (len(body) > 500 or len(plain) > 1):
        return TableEvidence(row_key=_record_key(reading.row))
    return TableEvidence()
