"""Bind a short value to authored field names, keeping other cells out of its score."""

import re
from unicodedata import normalize

from .query_language import query_tokens
from .query_intent import _comparison_query, _forms, _must_match_term, matched_query_terms
from ._query_scope import academic_year_key, observed_scope, scope_labels


_QUESTION = re.compile(
    r"얼마(?:인지|인가요|입니까|예요|야)?|비교(?:해|하면|해주세요)?|차이(?:는|점)?|"
    r"대조|구별|compare|comparison|differences?|versus|vs"
)
# Only relax unanswered measurement words for a named row/column intersection.
# Unit symbols are case sensitive. Never convert the number or its scale.
_UNIT_NAMES = {
    "초": "s", "분": "min", "시간": "h", "밀리초": "ms",
    "미터": "m", "센티미터": "cm", "밀리미터": "mm", "킬로미터": "km",
    "그램": "g", "킬로그램": "kg", "리터": "L", "밀리리터": "mL",
    "퍼센트": "%", "원": "원", "명": "명", "개": "개", "건": "건",
    "회": "회", "일": "일", "개월": "개월", "년": "년",
}
_SYMBOLS = set(_UNIT_NAMES) | set(_UNIT_NAMES.values())
_QUANTITY = re.compile(
    r"(?<!\w)(?:몇\s*(?P<unit>[a-zA-Z가-힣%]+?)(?:이야|야|인가요|인가|입니까|인지|이죠|죠|예요|이에요)?"
    r"|인원(?:은|이|을|수[는가를]?)?)"
    r"(?:\s+(?:알려줘|알려주세요|얼마야|얼마인가요))?[?.!\s]*$"
)
_FIELD_UNIT = re.compile(r"\(([^()]+)\)\s*$|\[([^\[\]]+)\]\s*$")


def table_context_text(text, table, headings, *, note=None, section_start=0):
    """Keep two adjacent non-empty labels and the paragraph after a table or note."""
    start, end = table.span
    before = text[max(section_start, start - 1000):start].rpartition("</table>")[2]
    labels = [line for line in before.splitlines() if line.strip()][-2:]
    after = note[0][1] if note else end
    following = text[after:after + 1000].lstrip().partition("\n\n")[0].partition("<table")[0]
    return "\n".join((*headings, *labels, table.caption.text if table.caption else "", following))


def _quantity_question(query):
    text = normalize("NFC", query)
    match = _QUANTITY.search(text)
    if not match:
        return None
    unit = match["unit"] or "명"
    if unit not in _SYMBOLS:
        return None
    prefix = text[:match.start()]
    if match["unit"] == "명":
        prefix = re.sub(r"(?<!\w)인원(?:은|이|수[는가]?)?\s+$", "", prefix)
    terms = set(query_tokens(text[len(prefix):])) - set(query_tokens(prefix))
    return terms, _UNIT_NAMES.get(unit, unit)


# Never infer a row key from position alone.
_ACADEMIC_HEADER = re.compile(r"학년도|[学學]年度?|academic[ \t]+year", re.I)
_YEAR_HEADER = re.compile(r"연도|년도|회계[ \t]*연도|(?:fiscal[ \t]+)?year", re.I)
_KEY = re.compile(
    r"구분|(?:[가-힣]+\s*)?대상|지원자|신청자|분류|항목|유형|종류|"
    r"(?:대학|기관|지역|지점|부서|품목|팀|도시|국가|부문|제품|회사|학교)(?:명)?|"
    r"category|group|item|type|name|team|region|country|city|product|location",
    re.I,
)
_NUMBER = re.compile(r"[\s+−–\-.,%₩$€0-9※†‡]+(?:원|명|개|건)?")
_UNIT = re.compile(r"단위|units?", re.I)
_MARK = re.compile(r"[※†‡]|\*+")
_SEPARATOR = "\n\x00\n"


def _label_terms(terms, plan):
    hints = {_must_match_term(term) for term in plan.must_include}
    return set(terms) | ((hints | set(plan.context_terms)) - set(plan.exclude_terms))


def _field_matches(text, plan, terms):
    """Do not treat a suffix of a different Korean recipient as a named field."""
    text = normalize("NFC", text)
    return frozenset(
        term
        for term in matched_query_terms(text, plan, terms)
        if not re.fullmatch("[가-힣]+", term)
        or any(re.search(r"(?<![가-힣])" + re.escape(form), text) for form in _forms(term, plan))
    )


def mentions_label(text, label):
    name = normalize("NFC", label.strip())
    return len(name) >= 2 and name in text and bool(re.search(r"(?<!\w)" + re.escape(name), text))


def needs_binding(table, terms, plan):
    """A named field must not fall back to the whole undifferentiated HTML block."""
    if not table.rows:
        return False
    if table.caption and not plan.scope_request.kinds and not plan.must_include and not plan.exclude_terms:
        from ._korean_table_grounding import bound_record
        from ._korean_table_layout import compact_measurement
        # Preserve the complete matrix for a general assertion when it fits.
        # Oversized tables and ones with attached notes are managed separately.
        if (record := bound_record(plan.raw_query, table, whole=True)) and not compact_measurement(table, record):
            return False
    terms = _label_terms(terms, plan)
    if table.caption and matched_query_terms(table.caption.text, plan, terms):
        return True
    for row in table.rows:
        for cell in row.cells:
            if cell.header and matched_query_terms(cell.text, plan, terms):
                return True
    return not has_text_values(table)


def has_text_values(table):
    """Whether some data cell holds more than a bare number or a header label."""
    # A plain data cell in the first column of a year matrix is a row
    # label, just as it would be in an explicit TH. It cannot stand in
    # for a missing value and release the full matrix as explanatory text.
    if table.caption and table.rows and len(table.rows[0].cells) > 1:
        head = table.rows[0].cells
        if (all(re.fullmatch(r"(?:19|20)\d{2} *년도?", normalize("NFC", h.text)) for h in head[1:])
                and all(len(row.cells) == len(head)
                        and all(is_measurement(c.text) for c in row.cells[1:])
                        for row in table.rows if not row.header)):
            return False
    return any(
        not cell.header and cell.text.strip() and not _NUMBER.fullmatch(cell.text)
        for row in table.rows
        for cell in row.cells
    )


def named_pipe_fields(lines, terms, plan):
    """Preserve a contiguous key + value + note when there are no competing values."""
    fields = lines[0].strip().strip("|").split("|")
    if len(lines) == 3 and len(fields) == 2 and _KEY.fullmatch(fields[0].strip()):
        return False
    if 500 < sum(map(len, lines)) <= 64_000 and "연도" in lines[0]:
        from ._korean_table_grounding import asks_for_annual_record
        if asks_for_annual_record(plan.raw_query):
            return True
    return bool(matched_query_terms(lines[0], plan, _label_terms(terms, plan)))


def bare_number_row(actual, headers, hits):
    """An unlabeled number and an institution or date do not identify the field."""
    return (
        not headers
        and any(_NUMBER.fullmatch(s.cell.text) for s in actual)
        and not any(not _NUMBER.fullmatch(term) for term in hits)
    )


def _choices(groups, compare):
    """The terms in a single label belong together, even in comparisons."""
    groups = {group for group in groups if group}
    if not groups:
        return ()
    if compare and len(groups) <= 128:
        return tuple(group for group in groups if not any(group < other for other in groups))
    return (frozenset().union(*groups),)


def _measurement_key(layout, header):
    """Recognize a rectangular grid of distinct names followed only by numbers.

    A text-valued competing field, a second possible key, a merged cell or
    explicit header links rule out this inference. TH labels need no inference.
    """
    if (
        not header.cell.header
        or not header.cell.text
        or any(scope_labels(header.cell.text))
        or re.search(r"[\d%()₩$€]", header.cell.text)
    ):
        return False
    width = len(layout.rows[header.top][1])
    names = set()
    for row, actual, owners in layout.rows:
        if row.header:
            continue
        if (
            not row.available
            or owners
            or len(actual) != width
            or width < 2
            or any(
                s.cell.header
                or s.cell.headers is not None
                or s.cell.colspan != 1
                or s.cell.rowspan != 1
                or not s.cell.quote_span
                for s in actual
            )
        ):
            return False
        name = normalize("NFC", actual[0].cell.text).strip()
        if any(scope_labels(name)):
            return False
        name = name.casefold()
        if (
            not any(c.isalpha() for c in name)
            or name in names
            or any(c.isdigit() for c in name)
            or not all(is_measurement(s.cell.text) for s in actual[1:])
        ):
            return False
        names.add(name)
    return len(names) > 1


def is_measurement(text):
    value = normalize("NFC", text).strip().rstrip("※†‡*")
    return bool(_NUMBER.fullmatch(value) and any(c.isdigit() for c in value))


def qualified_measurement(text, context):
    """A named row cannot override conflicting, missing or repeated note marks."""
    marks = _MARK.findall(text)
    if not marks or not is_measurement(text):
        return True
    note = next((part["text"] for part in context if part["kind"] == "footnote"), "")
    mark = _MARK.match(note)
    return bool(mark and marks == [mark[0]])


class TableFocus:
    """Topic terms live on a caption, a column, a row or the actual value.

    Section headings can provide wider context but cannot by themselves name
    a table field. Scope constraints and mandatory literals are checked by the
    caller on each selected cell and its own source labels.
    """

    def __init__(self, layout, table, heading, lead, terms, plan, note_text, unit_line="", *, location=None):
        compare = _comparison_query(plan)
        self.plan = plan
        self.topics = {
            term[:-1] if compare and re.fullmatch(r"[가-힣]{2,}(?:과|와)", term) else term
            for term in terms
            if not _QUESTION.fullmatch(term)
        }
        caption = table.caption.text if table.caption and table.caption.quote_span else ""
        self.context = _SEPARATOR.join(label for label in (heading, caption) if label)
        self.caption_terms = set(matched_query_terms(caption, plan, self.topics))
        self.shared = set(matched_query_terms(self.context, plan, self.topics))
        self.keys = {}
        self.labels = {}
        self.mentioned = set()
        self.columns = set(layout.columns)
        wanted = _label_terms(self.topics, plan)
        note_text = normalize("NFC", note_text)
        year_columns = [
            h
            for h in layout.columns
            if h.left == 0
            and h.right == 1
            and h.cell.available
            and h.cell.plain_span
            and _ACADEMIC_HEADER.fullmatch(normalize("NFC", h.cell.text.strip()))
        ]
        self.year_header = year_columns[0] if len(year_columns) == 1 else None
        corners = [
            h
            for h in layout.columns
            if h.left == 0
            and h.right == 1
            and h.cell.available
            and h.cell.quote_span
            and h.top in layout.leading_headers
        ]
        self.key_header = self.year_header
        calendar_key = False
        if len(corners) == 1:
            corner = corners[0]
            name = normalize("NFC", corner.cell.text.strip())
            calendar_key = bool(_YEAR_HEADER.fullmatch(name))
            if calendar_key or _KEY.fullmatch(name) or _measurement_key(layout, corner):
                self.key_header = corner
        self.multiple_rows = sum(not row.header for row, _, _ in layout.rows) > 1
        self.unit_headers = [
            h for h in layout.columns if _UNIT.fullmatch(normalize("NFC", h.cell.text.strip()))
        ]
        self.measurement_rows = set()
        for row, actual, owners in layout.rows:
            if not row.available:
                continue
            if self.key_header and not row.header and len(actual) + len(owners) > 1:
                first = next(s for s in (*owners, *actual) if s.left == 0)
                if (
                    not first.cell.header
                    and first.cell.available
                    and first.cell.text.strip()
                    and first.cell.quote_span
                    and first.right == 1
                    and (
                        self.year_header
                        or not _NUMBER.fullmatch(first.cell.text)
                        or calendar_key
                        and academic_year_key(first.cell.text)
                    )
                    and self.key_header in (layout.applicable(first) or ())
                ):
                    self.keys[row.span] = first
            if (
                self.unit_headers
                and not row.header
                and any(
                    not s.cell.header
                    and s is not self.keys.get(row.span)
                    and is_measurement(s.cell.text)
                    for s in actual
                )
            ):
                self.measurement_rows.add(row.span)
            for slot in actual:
                cell = slot.cell
                if not cell.header and self.keys.get(row.span) is not slot:
                    continue
                if not cell.quote_span or not cell.available:
                    continue
                self.labels[slot] = _field_matches(cell.text, plan, wanted)
                name = normalize("NFC", cell.text.strip())
                if mentions_label(note_text, name):
                    self.mentioned.add(name)
        self.axes = (
            _choices((hits for h, hits in self.labels.items() if h in self.columns), compare),
            _choices((hits for h, hits in self.labels.items() if h not in self.columns), compare),
        )
        self.quantity = _quantity_question(plan.raw_query)
        if self.quantity and not self._unique_axes():
            self.quantity = None
        self.named = set().union(*self.labels.values())
        if lead and not self.named:
            # A remote heading can identify the broader subject but cannot
            # supply a missing field for every column in an unrelated table.
            self.shared = self.caption_terms | self.shared.intersection(
                matched_query_terms(lead, plan, self.topics)
            )
        named = self.named.intersection(self.topics) or self.named and self.shared
        self.active = bool(self.labels and (self.caption_terms or named))
        self.keep_record = False
        self.measurement = None
        self.requires_note = False
        self.missing_note = False
        if location and location.get("lookup_columns"):
            from ._korean_table_lookup import lookup_measurement

            self.measurement = lookup_measurement(layout, location)
            self.active = True
            self.key_header = self.year_header = None
            self.missing_note = self.measurement is None
            return
        if table.span[1] - table.span[0] <= 512_000 and len(table.rows) <= 1024:
            from ._korean_table_grounding import bound_record, may_select_record
            from ._korean_table_layout import compact_measurement
            if may_select_record(plan) and (location or table.span[1] - table.span[0] > 500 or plan.scope_request.kinds
                                            or note_text or unit_line or any(
                                                _MARK.search(c.text) for row in table.rows for c in row.cells)):
                record = bound_record(plan.raw_query, table, heading=heading, note=note_text, unit_line=unit_line,
                                      nearby=bool(location and "adjacent_text" in location))
                if record:
                    if record.result == "missing_note":
                        self.missing_note = True
                        return
                    self.measurement = compact_measurement(table, record, layout)
                    self.keep_record = self.measurement is None
                    self.requires_note = record.result == "footnote"
                    self.active = True
                    if self.measurement:
                        self.key_header = None

    def _unique_axes(self):
        """Require separate, unambiguous names on both axes before relaxing a term."""
        columns, rows = self.axes
        if len(columns) != 1 or len(rows) != 1:
            return False
        for column, choices, other in ((True, columns, rows), (False, rows, columns)):
            if not (choices[0].intersection(self.topics) - other[0]):
                return False
            matches = [
                h for h, hits in self.labels.items()
                if (h in self.columns) == column and choices[0] <= hits
            ]
            if len(matches) != 1:
                return False
            cell = matches[0].cell
            if matches[0] == self.key_header or (cell.colspan if column else cell.rowspan) != 1:
                return False
        return True

    def isolate(self, row_hits, multiple):
        if self.measurement:
            return True
        # An asserted quantity can require several sibling cells (date,
        # subject and value). Keep their source row with its original headers.
        if self.keep_record:
            return False
        return self.active and bool(
            self.caption_terms
            or self.year_header
            and "academic_year" in self.plan.scope_request.wanted
            or not self.topics.issubset(row_hits)
            or multiple
            and self.axes[1]
        )

    def row_key(self, slot, attached):
        if self.measurement:
            return self.measurement.keys if slot == self.measurement.value else ()
        if self.year_header:
            # Real TH row labels are already bound by the source's header map.
            labels = [h for h in attached if not h.row.header and h.left == 0 and h.right == 1]
            if labels:
                return labels if len(labels) == 1 else []
        key = self.keys.get(slot.row.span)
        return [key] if key and key is not slot and slot.cell.headers is None else []

    def context_labels(self, slot, headers, keys, units):
        """Reject a detached number if a required label cannot be quoted with it."""
        if self.measurement:
            assert slot is self.measurement.value
            unit = self.measurement.unit
            return self.measurement.headers, unit.cell if unit else None
        if not is_measurement(slot.cell.text):
            return headers, None
        if (
            not all(h.cell.quote_span and h.cell.text for h in (*headers, *keys))
            or slot.cell.rowspan != 1
        ):
            return None
        if (
            (self.multiple_rows or self.key_header)
            and not keys
            and not any(h not in self.columns for h in headers)
        ):
            return None
        if not self.unit_headers:
            return headers, None
        # One dedicated unit column can qualify one measurement in this row.
        # Do not borrow a unit from another value or a different record.
        if len(self.unit_headers) != 1:
            return None
        header = self.unit_headers[0]
        fields = [s for s, (linked, _) in units.items() if header in linked]
        if len(fields) != 1 or not header.cell.quote_span:
            return None
        unit = fields[0]
        if (
            unit is slot
            or unit.top != slot.top
            or not unit.cell.quote_span
            or not unit.cell.text
            or unit.cell.colspan != 1
            or unit.cell.rowspan != 1
            or is_measurement(unit.cell.text)
            or any(is_measurement(s.cell.text) for s in units if s is not slot and s not in keys)
        ):
            return None
        return (*headers, header), unit.cell

    def resolve_note(self, layout, note):
        """An unmarked or unmatched note needs one unambiguous named destination."""
        if self.requires_note or not note or not self.mentioned:
            return note
        owner = None
        for row, actual, _ in layout.rows:
            if row.header or not row.available:
                continue
            for slot in actual:
                if slot.cell.header or self.keys.get(row.span) is slot:
                    continue
                if not (note[1][0] <= slot.cell.span[0] < slot.cell.span[1] <= note[1][1]):
                    continue
                attached = layout.applicable(slot)
                if attached is None:
                    return None
                names = {
                    normalize("NFC", h.cell.text.strip())
                    for h in (*attached, *self.row_key(slot, attached))
                }
                if self.mentioned <= names:
                    if owner is not None:
                        return None
                    owner = slot.cell.span
        return (note[0], owner) if owner else None

    def matches_field(self, slot, attached, keys):
        """A competing field cannot supply missing terms."""
        if self.keys.get(slot.row.span) is slot:
            return False
        labels = (*attached, *keys)
        if keys and self.key_header:
            labels = (*labels, self.key_header)
        if slot.row.span in self.measurement_rows:
            if any(unit in attached for unit in self.unit_headers):
                return False
            if is_measurement(slot.cell.text):
                labels = (*labels, *self.unit_headers)
        if not any(h.cell.header and h.cell.text for h in attached):
            return False
        # Several sibling column names on one spanning value cannot establish
        # which of the named fields a short answer refers to.
        columns = [h for h in attached if h in self.columns and h.cell.text]
        if len({h.top for h in columns}) < len(columns):
            return False
        for is_column, choices in zip((True, False), self.axes, strict=True):
            if choices:
                hits = set().union(
                    *(self.labels.get(h, ()) for h in labels if (h in self.columns) == is_column)
                )
                if not any(group <= hits for group in choices):
                    return False
        return True

    def match(self, slot, attached, keys):
        if self.measurement:
            return slot == self.measurement.value
        if not self.matches_field(slot, attached, keys):
            return False
        missing = self.topics - self.named - self.shared
        if not missing or missing.issubset(matched_query_terms(slot.cell.text, self.plan, missing)):
            return True
        if not self.quantity or self.unit_headers or not is_measurement(slot.cell.text):
            return False
        terms, unit = self.quantity
        if not missing <= terms or slot.cell.colspan != 1:
            return False
        # Do not borrow a unit from a sibling, caption or a different level.
        columns = [h for h in attached if h in self.columns]
        if len(columns) != 1:
            return False
        label = normalize("NFC", columns[0].cell.text)
        match = _FIELD_UNIT.search(label)
        if not match or any(c in label[:match.start()] for c in "()[]"):
            return False
        token = (match[1] or match[2]).strip()
        embedded = re.findall(r"[원명개건%₩$€]", slot.cell.text)
        return _UNIT_NAMES.get(token, token) == unit and (not embedded or embedded == [unit])


def table_scope_labels(tables, plan):
    """Collect potentially applicable scopes before deciding to keep a document.

    A table caption may disambiguate its own data, never an unrelated paragraph.
    Reuse the selector's header associations and field constraints. This inventory
    cannot establish a quote or satisfy a mandatory literal.
    """
    kinds = plan.scope_request.kinds
    wanted = plan.scope_request.wanted
    topics = {t for t in plan.core_terms if not any(scope_labels(t, kinds))}
    groups = {}
    for table in tables:
        if table.quoted or not table.rows or table.withheld == (table.span,):
            continue
        layout = table.layout()
        if layout is None:
            continue
        focus = TableFocus(layout, table, "", "", topics, plan, "")
        caption = (
            observed_scope(table.caption.text, kinds, requested=wanted)
            if table.caption and table.caption.plain_span
            else {}
        )
        cache = {}

        def inventory(cell):
            if cell.span not in cache:
                cache[cell.span] = observed_scope(cell.text, kinds, requested=wanted)
            return cache[cell.span]

        for row, actual, owners in layout.rows:
            if row.header or not row.available or len(actual) + len(owners) > 128:
                continue
            row_keys = tuple(owner for owner in owners if focus.keys.get(owner.row.span) is owner)
            for slot in actual:
                if slot.cell.header or not slot.cell.text.strip("\x00 \t\r\n"):
                    continue
                attached = layout.applicable(slot)
                if attached is None or not all(h.cell.available for h in attached):
                    continue
                keys = focus.row_key(slot, attached)
                if any(focus.axes) and not focus.matches_field(slot, attached, keys):
                    continue
                fields = (*attached, *keys, *row_keys)
                hits = focus.caption_terms.union(*(focus.labels.get(h, ()) for h in fields))
                hits.intersection_update(focus.topics)
                # A repeated topic inside one data value cannot make its own
                # labeled field more specific than another edition's same field.
                if focus.topics and not hits:
                    hits.update(matched_query_terms(slot.cell.text, plan, focus.topics))
                if focus.topics and not hits:
                    continue
                local = {}
                if focus.year_header and keys and "academic_year" in kinds:
                    if year := academic_year_key(keys[0].cell.text):
                        local["academic_year"] = {year}
                for unit in (slot, *fields):
                    for kind, values in inventory(unit.cell).items():
                        local.setdefault(kind, set()).update(values)
                labels = groups.setdefault(frozenset(hits), {})
                if len(groups) > 64:
                    # An incomplete inventory cannot establish a definite contradiction.
                    return {}, set()
                for kind, values in {**caption, **local}.items():
                    # A specifically named field and its caption have to agree.
                    # An empty set here also blocks inheriting the opposite heading.
                    combined = labels.setdefault(kind, set())
                    if kind not in caption or values <= caption[kind]:
                        combined.update(values)
    # A reference table sharing just a recipient cannot cancel a mismatch in
    # the named recipient + subject. Keep distinct explicit comparison targets.
    result, subjects = {}, set()
    compare = _comparison_query(plan)
    for hits, labels in groups.items():
        if not compare and any(hits < other for other in groups):
            continue
        subjects.update(hits)
        for kind, values in labels.items():
            result.setdefault(kind, set()).update(values)
    return result, subjects
