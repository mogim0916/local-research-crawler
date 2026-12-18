"""Withhold only unambiguous conflicts in one rectangular year or item table."""

from decimal import Decimal
import re
from typing import NamedTuple

from ._korean_claim import QUOTE, _OPEN
from ._korean_institution import _CAUTION


_TABLE = re.compile(r"(?<!\w)표(?:의|를|에|에서|에는|에서는|로|상)?(?!\w)")
_OTHER_REQUEST = re.compile(
    r"상태|여부|사유|이유|\b왜\b|과정|오류|불일치|상반기|하반기|"
    r"확인|진위|반례|는지|맞[나아]|[됐혔왔]나|되었나|(?:정정|수정)\s*이?전|환산|변환|계산|바꿔|바꾸|"
    r"각각|그리고|또는|및|[,·/]|(?<!단위)(?<!연도)[와과]\s(?! *비고(?:를)?(?!\w))"
)
_AMOUNT = r"(?:값|수치|치|수량|숫자|인원|금액|건수)"
_YEAR_HEADER = re.compile(r"(?:(?:등록|집계|조사|기준|보고|수집|발생|회계|통계|측정|관측|실적) *)?(?:연도|년도)")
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
_MEASURE = r"(?:[십백천만억조]{1,2} +)?[가-힣A-Za-z%㎡㎥²³]{1,10}"
_FIELD = re.compile(rf"([가-힣 ·]{{2,60}}?)(?: *\( *(?:단위 *[:：] *)?({_MEASURE}) *\))?")
_NUMBER = r"[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?"
_VALUE = re.compile(rf"(?P<number>{_NUMBER})(?: *(?P<unit>{_MEASURE}))?")
_OTHER_NUMBER = re.compile(r"(?<!\d)(?!(?:19|20)\d{2}년)\d")


def _other_evidence(outside):
    # Another table, a unit declaration or a possible replacement number in
    # prose makes a document-wide rejection unsafe. A year alone is not a value.
    if re.search(r"(?m)^ *\||단위|<", outside) or _OTHER_NUMBER.search(outside):
        return True
    # A column describing whether a revision occurred is not a revision.
    # A corrected year is alternate evidence, a dated progress report isn't.
    return any(re.search(r"(?:정정|수정|번복)(?! *여부)", clause)
               and re.search(r"잠정|확정|최종|(?:19|20)\d{2}년도?으?로", clause)
               for clause in re.split(r"[.\n。]", outside))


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
    if not 2 <= width <= 5:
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
    if not 2 <= len(header) <= 5:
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
    symbol = {"㎡": "m²", "제곱미터": "m²", "㎥": "m³", "세제곱미터": "m³"}.get(symbol, symbol)
    for family in (("mm", "cm", "m", "km"), ("mm²", "cm²", "m²", "km²"), ("mm³", "cm³", "m³", "km³"),
                   ("g", "kg"), ("mL", "L"), ("ms", "s", "min", "h")):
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
    subject = re.split(r"(?<!\w)(?:자료|표|연보|통계표|보고서)에서 +", prefix)[-1]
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


_ROW = re.compile(r"(?<!\w)(?:행|줄|(?:실적|집계|통계)표)(?:을|를|의|에|에서|이|은|만)?(?!\w)")
_CLASSIFIED = re.compile(
    r"(?<!\w)(\d{4}) *년도?(?:의|에는?)? +([가-힣][가-힣 ]{1,79}?) +"
    rf"(확정|정정|수정|최종)(?:된|한)? *(?:{_AMOUNT}|실적|결과)(?:[이가은는을를])? +"
)
_WRITTEN = r"(?:적힌|기재된|표시된|나온|기록된)"
_EXPECTED = re.compile(
    rf"({_NUMBER}) *({_MEASURE}?)(?:"
    r"이?라면|이?면|일 +(?:때|경우)|(?:인|이?라는) +(?:행|표|줄)"
    rf"|(?:으?로|이?라고) +(?:{_WRITTEN}|"
    r"(?:적혀|나와|쓰여|(?:기재|표시|기록)(?:되어|돼)) +있(?:으면|어[?？] +맞으면)))"
)
# An action modifying the quoted row must also name a column's subject.
# A date before such a verb is not a measurement.
_DECLARED = re.compile(
    rf"(?<!\S)(?!(?:19|20)\d{{2}}년)({_NUMBER}) *({_MEASURE}?)"
    r"(?:(?:이?라|(?:이었|였)다)(?:는|고)|인(?= +(?:행|표|줄))"
    rf"|으?로 +(?:(확정)(?:된|(?:됐|되었)(?:다는|다고|음[을이]?))|{_WRITTEN})"
    r"|[을를]? +(?P<action>[가-힣]{2,16})(?:[한된]|[했됐]다[는고]))(?!\w)"
)
_DECLARED_STATUS = re.compile(
    r"(?<!\w)(확정|잠정|최종)(?:된|한| *(?:치|값|수치)(?:[은는이가의]|으?로)?)?(?!\w)"
)
_EVIDENCE = re.compile(r"근거|증거|보여|나타내|뒷받침|입증|명시|적힌|기재|표시|기록|나온")
_DISPUTE = re.compile(
    r"틀리|틀린|틀렸|다르|반대|잘못|아닐|반박|반증|반론|부정|거짓|검증|검토|의혹|의문|대비|맞[는을]"
)


def _decimal(text):
    return Decimal(text.replace(",", "").replace("−", "-"))


def _claim_year(query, quantity):
    from .query_intent import _single_year_label

    # Ignore only the bound quantity (which can contain a comma or resemble
    # a year). A second amount, another year or a counterexample is ambiguous.
    rest = query[:quantity.start()] + " " + query[quantity.end():]
    if (len(re.findall(r"\d+", rest)) != 1 or _QUANTITY.search(rest)
            or re.search(r"정정|수정", query[quantity.end():])
            or _OTHER_REQUEST.search(rest) or _DISPUTE.search(rest)):
        return None
    return _single_year_label(rest.replace("단위까지", "단위"))


class _Figure(NamedTuple):
    year: str
    item: str
    status: str | None
    unit: tuple | None
    amount: Decimal | None
    implicit: bool = False
    action: str | None = None


def _classified_request(query):
    if _UNCONFIRMED.search(query) or not (request := _CLASSIFIED.search(query)):
        return None
    year, item, status = request.groups()
    amount = _EXPECTED.match(query, request.end())
    quantity = amount or _QUANTITY.match(query, request.end())
    if not quantity or _claim_year(query, quantity) != year:
        return None
    unit = amount[2] if amount else quantity[1] or quantity[2]
    requested = _measure(unit) if unit else None
    if unit and not requested:
        return None
    return _Figure(year, item, status, requested, _decimal(amount[1]) if amount else None)


def _declared_request(query, columns, year_header):
    """Bind the actual value header, leaving the complete item name, not a substring."""
    from ._preserved_table import _axis_label
    from .query_intent import _YEAR_LABEL

    amount = _DECLARED.search(query)
    if (not amount or not (unit := _measure(amount[2])) or not (year := _claim_year(query, amount))
            or _OPEN.search(query) or re.search(r"인지|여러|모든|없", query)):
        return None
    # The row must be quoted as support for this figure. A statistic mentioned
    # as background to an open-ended search is not a requirement on the source.
    tail = query[amount.end():]
    target = _ROW.search(tail) or _TABLE.search(tail)
    if not target or re.search(r"[.!?。！？]\s+\S", tail):
        return None
    subject, before = _YEAR_LABEL.subn(" ", query[:amount.start()])
    link, after = _YEAR_LABEL.subn(" ", _TABLE.sub(" ", tail[:target.start()]))
    if (before + after != 1 or re.search(r"[.?!？]", subject + link)
            or not (_EVIDENCE.search(link) or set(link.split()) <= {"원문", "해당", "한", "그"})):
        return None
    statuses = _DECLARED_STATUS.findall(subject)
    if amount[3]:
        statuses.append(amount[3])
    subject = _DECLARED_STATUS.sub(" ", subject).strip()
    rest = subject + " " + tail
    if len(statuses) > 1 or _UNCONFIRMED.search(rest) or re.search(r"확정|최종", rest):
        return None
    action = amount["action"]
    field = columns.field
    year_kind = year_header.removesuffix("연도").strip()
    if not _YEAR_HEADER.fullmatch(year_header) and action != year_kind:
        return None
    if action and (_OTHER_REQUEST.search(action) or _DISPUTE.search(action)
                   or (action != year_kind and not field.startswith(action))):
        return None
    axis = _axis_label(field)
    title = axis.search(subject)
    if action and not title:
        subject = re.sub(r"으?로$", "", subject)
        title = axis.search(subject)
    if action or columns.inferred or not title:
        # An extra clause between the row and the quotation request can
        # expressly allow a different figure, even in a declarative query.
        quote = QUOTE.search(tail, target.end())
        if not quote:
            return None
        between = _TABLE.sub(" ", tail[target.end():quote.start()])
        if set(between.split()) - {"원문", "단위까지"}:
            return None
    if title and title.end() == len(subject):
        item = subject[:title.start()].strip()
        return _Figure(year, item, statuses[0] if statuses else None, unit, _decimal(amount[1]), action=action)
    # A shortened quotation still needs an independent link to the measure:
    # the event at the end of the item name or a verb naming the result.
    if (title or statuses or columns.state is not None or columns.inferred
            or not re.search(r"[가-힣][이가은는을를]$", subject)):
        return None
    stem = action or subject[:-1].split()[-1]
    measure = field.removeprefix(stem).strip()
    if (len(stem) < 2 or not field.startswith(stem)
            or not (_RESULT.fullmatch(measure) or re.fullmatch(r"[가-힣]수", measure))):
        return None
    return _Figure(year, subject, None, unit, _decimal(amount[1]), implicit=True, action=action)


def _item_keys(request):
    # An apparent source attribution may be part of the item's actual name.
    # Consider both readings and abstain if they name different rows.
    item = request.item
    forms = [item]
    forms.extend(item[m.end():] for m in re.finditer(r"(?:에서(?:는)?|의) +", item))
    keys = {form.replace(" ", "") for form in forms if _LABEL.fullmatch(form)}
    ending = r"[의에]$" if request.action else r"의$"
    if request.implicit:
        ending = r"[이가은는을를]$"
    return keys | {re.sub(ending, "", key) for key in keys}


class _Columns(NamedTuple):
    year: int
    label: int
    state: int | None
    result: int
    unit: int | None
    field: str
    field_unit: str | None
    inferred: bool


def _classified_columns(header, rows):
    from ._table_focus import _KEY

    years = [i for i, name in enumerate(header)
             if _YEAR_HEADER.fullmatch(name) or re.fullmatch(r"[가-힣]{2,16} *연도", name)]
    states = [i for i, name in enumerate(header) if _STATUS.fullmatch(name)
              or re.fullmatch(r"(?:집계|자료|결과|발표|처리|통계) *(?:구분|단계|상태)", name)]
    units = [i for i, name in enumerate(header) if name == "단위"]
    labels = [i for i, name in enumerate(header) if _ITEM.fullmatch(name) or _KEY.fullmatch(name)
              or re.fullmatch(r"(?:[가-힣]+ *)?(?:사업|활동|종목|분야|항목|유형|종류)(?:명)?", name)]
    # A lone 구분 is an item key. It can classify a separately named item.
    if not states and len(labels) > 1:
        states = [i for i in labels if header[i] == "구분"]
        labels = [i for i in labels if i not in states]
    values = set(range(len(header))).difference(years, states, units, labels)
    # Some annual tables name the entities directly. Require one plain text
    # column and later check the other column's number and unit in every row.
    inferred = not labels
    if inferred and not states and len(years) == 1 and len(values) == 2 and rows:
        labels = [i for i in values if _LABEL.fullmatch(header[i]) and header[i] != "비고"
                  and _LABEL.fullmatch(rows[0][i])]
        values.difference_update(labels)
    if len(years) != 1 or len(labels) != 1 or len(states) > 1 or len(units) > 1 or len(values) != 1:
        return None
    result, = values
    field = _FIELD.fullmatch(header[result])
    title = field[1] if field else header[result]
    if title.replace(" ", "") == header[labels[0]].replace(" ", ""):
        return None
    if field or _RESULT.fullmatch(title) or re.fullmatch(_AMOUNT, title):
        return _Columns(years[0], labels[0], states[0] if states else None, result,
                        units[0] if units else None, title, field[2] if field else None, inferred)


def _status_matches(status, observed):
    """None means that even an explicitly different spelling may be compatible."""
    if observed in {"잠정치", "확정치"}:
        observed = observed[:-1]
    if status == observed:
        return True
    if status is None:
        return True if observed in {"확정", "잠정", "최종"} else None
    if status == "잠정":
        return False if observed == "확정" else None
    # A correction can itself be confirmed. A plain confirmation does not
    # identify the separate correction expressly requested by the reader.
    if _UNCONFIRMED.fullmatch(observed) or (status == "정정" and observed == "확정"):
        return False
    return None


def _parallel_label(item, other, labels):
    """One different modifier, not a missing prefix or a possible short name."""
    expected, observed = item.split(), other.split()
    if len(labels) < 2 or len(expected) != len(observed) or expected[-1] != observed[-1]:
        return False
    differences = [(a, b) for a, b in zip(expected, observed) if a != b]
    if len(differences) != 1:
        return False
    left, right = differences[0]
    key = "".join(expected)
    return (left not in right and right not in left
            and all(name.endswith(expected[-1]) and name not in key and key not in name for name in labels))


def _classified_conflict(query, header, rows):
    """Bind a quotation to one annual observation, independent of column order."""
    if len(header) < 3 or not (columns := _classified_columns(header, rows)):
        return None
    year_header = header[columns.year]
    request = None
    if (columns.state is not None and columns.unit is None and _YEAR_HEADER.fullmatch(year_header)
            and (_RESULT.fullmatch(columns.field) or re.fullmatch(_AMOUNT, columns.field))):
        request = _classified_request(query)
    request = request or _declared_request(query, columns, year_header)
    if not request:
        return None
    keys = _item_keys(request)
    if not keys or (request.status and columns.state is None):
        return None

    check_all = request.implicit or columns.inferred or request.action is not None
    if check_all and (keys.intersection(name.replace(" ", "") for name in header)
                      or any(_measure(key) for key in keys)):
        return None
    measures = set()
    seen = set()
    alternatives = []
    named = set()
    dated = False
    matching = []
    for row in rows:
        date = _YEAR_CELL.fullmatch(row[columns.year])
        name = _LABEL.fullmatch(row[columns.label])
        if not date or not name or name[1]:
            return None
        key = name[2].replace(" ", "")
        if key not in keys and not check_all:
            continue
        # A free-form note can itself supply a correction to the year or value.
        observed = row[columns.state] if columns.state is not None else None
        applies = _status_matches(request.status, observed)
        value = _VALUE.fullmatch(row[columns.result])
        if not value or applies is None:
            return None
        unit = row[columns.unit] if columns.unit is not None else None
        scales = {_measure(text) for text in (columns.field_unit, value["unit"], unit) if text}
        if len(scales) != 1 or None in scales:
            return None
        scale, = scales
        if check_all:
            measures.add(scale)
            if len(measures) != 1 or (date[1], key) in seen:
                return None
            seen.add((date[1], key))
            if request.implicit and scale[0] != request.unit[0]:
                return None
            if key not in keys:
                if (request.implicit and date[1] == request.year and request.unit == scale
                        and request.amount == _decimal(value["number"])):
                    alternatives.append(name[2])
                continue
        named.add(key)
        if date[1] == request.year:
            dated = True
            if applies:
                matching.append((value["number"], scale))
    if not named and len(alternatives) == 1:
        # Do not infer a conflict from a mere missing name. A unique figure
        # in the requested year must explicitly belong to a parallel label.
        if _parallel_label(request.item[:-1], alternatives[0], {key for _, key in seen}):
            return "table_row_mismatch"
    if len(named) != 1:
        return None
    if not dated:
        return "table_row_mismatch"
    if not matching:
        return "table_status_mismatch"
    if len(matching) != 1:
        return None
    number, unit = matching[0]
    if request.unit and unit != request.unit:
        return "table_unit_mismatch"
    if request.amount is not None and _decimal(number) != request.amount:
        return "table_value_mismatch"
    return None


def year_table_conflict(query: str, body: str, *, tables=None) -> str | None:
    """Do not interpret general searches, comparisons or conversion requests."""
    if (len(query) > 500 or len(body) > 64_000 or not ("|" in body or "<" in body)
            or not (_TABLE.search(query) or _ROW.search(query)) or not ("인용" in query or "그대로" in query)
            or _CAUTION.search(query) or query.count("단위") > 1):
        return None
    if not (table := _single_table(body, tables)):
        return None
    header, rows = table
    if reason := _classified_conflict(query, header, rows):
        return reason
    if (_UNCONFIRMED.search(query) or not _TABLE.search(query)
            or _OTHER_REQUEST.search(query) or not (request := _request(query))):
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
