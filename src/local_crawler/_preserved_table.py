"""Read a named measurement from a table the Markdown keeps as source HTML."""

from collections import Counter
from dataclasses import replace
import re
from unicodedata import normalize

from ._korean_institution import _CAUTION, _SOURCE, conflicting_publisher
from ._table_focus import _UNIT_NAMES, mentions_label, table_context_text
from ._table_source import (
    MAX_TABLE_MARKDOWN_CHARS, TableVisibility, _MarkupLimit, _TableMarkup, source_tables,
)
from .html_encoding import decode_html
from .html_render import labelled_table_html
from .html_tree import parse_decoded_html
from .query_intent import _PROTECTED_TEX, _literal_parser


TABLE_NOTICE = "[병합 셀이 있는 원문 표 — 행·열 관계 확인 필요]\n"
# Use the same spellings as ordinary HTML tables, restricted to named physical
# units. Neither a year (calendar or elapsed) nor an inferred scale is safe here.
_UNITS = {symbol: symbol for symbol in "일 h min s ms m cm mm km g kg L mL m/s km/s".split()}
_UNITS.update({name: symbol for name, symbol in _UNIT_NAMES.items() if symbol in _UNITS})
_UNITS.update({"K": "K", "켈빈": "K", "AU": "AU", "천문단위": "AU"})
_TOKEN = "|".join(map(re.escape, _UNITS))
_HEADER_UNIT = re.compile(rf"\( *({_TOKEN}) *\)")
_FIELD = re.compile(r"([가-힣 ]{2,80})" + _HEADER_UNIT.pattern)
_ENDING = r"(?:인지|인가요|인가|이야|야|입니까|이죠|죠|이에요|예요)?"
# A near miss still needs to withhold the entire table. Only the exact,
# case-sensitive question and source header below can identify a cell.
_WITHHOLD = "|".join(map(re.escape, sorted(set(_UNIT_NAMES) - set(_UNITS))))
MEASUREMENT_CUE = re.compile(rf"며칠|몇\s*(?:일|년|(?:{_TOKEN}|{_WITHHOLD}|%|도){_ENDING}(?!\w))", re.I)
MEASUREMENT_QUESTION = re.compile(
    rf"([가-힣 ]{{4,100}}) (?:며칠|몇 ?({_TOKEN})){_ENDING}"
    r"(?: (?:찾아줘|알려줘|알려주세요|찾아주세요))?[.?!？]?"
)
_VALUE = re.compile(r"<td>\s*[+−-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?[※†‡]?\s*</td>")
_EXTRA_FIELD = re.compile(r"단위|비고|주석|조건|제한(?:조건)?|유의사항|예외(?:조건)?|units?|notes?", re.I)
_UNIT_DECLARATION = re.compile(r"단위(?:\s*[:：]|는|가|로)|\b(?:단위|units?)\b", re.I)
_QUALIFIER = re.compile(
    r"[※†‡]|^\s*(?:단[, ]|다만|예외|\*)|예시|가상|없|아니|아닌|아님|아닙|않|"
    r"미(?:제공|발표|공개|확인)|제외|\b(?:not|except|unless)\b", re.M | re.I,
)


# A line holding only links, written plain or as list items.
_LINK_LINE = re.compile(r"(?:(?:[-*+]|\d+\.) )?(?:\[(?:\\.|[^\\\]])*\]\([^ )]*(?: \"[^\"]*\")?\) *)+")
_LINK_LABEL = re.compile(r"\[((?:\\.|[^\\\]])*)\]\(")


def _directory_entries(text):
    """(label, end of its line) for each link or line of a directory written as text."""
    end = 0
    for line in text.splitlines(keepends=True):
        end += len(line)
        if stripped := line.strip():
            for label in _LINK_LABEL.findall(stripped) if _LINK_LINE.fullmatch(stripped) else [stripped]:
                yield label, end


def navigation_prefix(tree, introduction):
    """Locate a flattened directory starting with two in-page skip links.

    Desktop and mobile menus can collapse into one copy during extraction.
    Require a source link for each occurrence and stop before the first
    unmatched line, including any modal text or article heading.
    """
    from ._navigation_evidence import _SUBSTANTIVE, protected_statement

    entries = list(_directory_entries(introduction))
    if (len(entries) < 2 or not re.fullmatch(r"본문 *바로 *가기", entries[0][0])
            or not re.fullmatch(r"(?:대|주|전체)?메뉴 *바로 *가기", entries[1][0])):
        return 0
    links = Counter()
    skip = {label for label, _ in entries[:2]}
    for node in tree.iter("a", "table"):
        if node.tag == "table":
            break
        if href := node.get("href"):
            label = " ".join("".join(node.itertext()).split())
            if label not in skip or href.startswith("#") and len(href) > 1:
                links[label] += 1

    repeated_end = 0
    seen, repeated = set(), set()
    for label, end in entries:
        # Dots inside uppercase domain labels are not sentence boundaries.
        if (not label or not links[label] or len(label) > 40 or protected_statement(label)
                or _QUALIFIER.search(label) or _SUBSTANTIVE.search(re.sub(r"(?<=[A-Z])\.(?=[A-Z])", "", label))):
            break
        links[label] -= 1
        if label in seen and label not in skip:
            repeated.add(label)
            repeated_end = end
        seen.add(label)
    # Stop at the last repeated item. A following standalone link can be evidence.
    return repeated_end if len(repeated) >= 2 else 0


def preserved_table_ranges(page, response):
    """Check the original DOM before trusting any table markup in the Markdown.

    Compare complete serialized elements in order. An example, a pruned label
    or even a single removed inline digit must not acquire cell coordinates.
    """
    text = page["markdown"]
    quality = page.get("quality", {})
    count = quality.get("complex_tables")
    if (not count or count != quality.get("preserved_tables") or quality.get("code_blocks")
            or max(len(text), len(response.content)) > MAX_TABLE_MARKDOWN_CHARS
            or text.count("<table") != count or "```" in text
            or "scope=" not in text or not _HEADER_UNIT.search(text)):
        return ()
    decoded, encoding, _ = decode_html(response.content, response.url, response.content_type)
    scanner = _TableMarkup(decoded)
    try:
        scanner.feed(decoded)
        scanner.close()
    except (_MarkupLimit, ValueError, AssertionError):
        return ()
    if (encoding.get("uncertain") or len(scanner.tables) != count
            or any(t.invalid or not t.end for t in scanner.tables)):
        return ()
    tree = parse_decoded_html(decoded)
    if tree is None:
        return ()
    visibility = TableVisibility(tree, "", _literal_parser(), _PROTECTED_TEX)
    spans = []
    end = 0
    for node in tree.iter("table"):
        if (len(spans) >= count or not visibility.complete(node)
                or next(node.iterancestors("blockquote"), None) is not None):
            return ()
        markup = labelled_table_html(node)
        start = text.find(markup, end)
        if start < 0:
            return ()
        end = start + len(markup)
        spans.append([start, end])
    return spans if len(spans) == count else ()


def _measurement_subject(plan, introduction):
    """Keep a publisher qualifier out of both axes, never add it to the quote."""
    query = " ".join(normalize("NFC", plan.raw_query).split())
    match = MEASUREMENT_QUESTION.fullmatch(query)
    if not match or _CAUTION.search(query):
        return None
    words = match[1].split()
    if source := _SOURCE.fullmatch(words[0]):
        named = re.compile(rf"(?:[A-Z]{{2,12}} +)?{source[1]}")
        if words[1:2] != ["자료에서"] or not any(named.fullmatch(label) for label, _ in _directory_entries(introduction)):
            return None
        words = words[2:]
    if len(words) >= 2:
        return words[0], "".join(words[1:]), _UNITS[match[2] or "일"], source[1] if source else None
    return None


def _field_unit(label, field):
    # Korean field names may be spaced differently. Inside a unit, spaces
    # matter (e.g. m s and ms are not the same measurement).
    if match := _FIELD.fullmatch(label):
        name = match[1].replace(" ", "")
        if 2 <= len(name) <= 40 and field in {
                name + ending for ending in ("", "이", "가", "은", "는")}:
            return _UNITS[match[2]]
    return None


def _intersection(table, column, label, text):
    # A later rowspan may overrun its group. Only a complete, rectangular
    # prefix with no merges can be interpreted independently of that tail.
    stop = next(i for i, row in enumerate(table.rows) if label in row.cells) + 1
    prefix = table.rows[:stop]
    width = len(prefix[0].cells)
    if not 2 <= width <= 128 or column not in prefix[0].cells:
        return None
    for i, row in enumerate(prefix):
        if len(row.cells) != width or row.header != (i == 0):
            return None
        if any(c.rowspan != 1 or c.colspan != 1 or c.headers is not None
               or c.header != (i == 0 or j == 0) for j, c in enumerate(row.cells)):
            return None
    layout = replace(table, rows=prefix).layout()
    if layout is None:
        return None
    slot = layout.rows[-1][1][prefix[0].cells.index(column)]
    attached = layout.applicable(slot)
    if (not attached or {h.cell for h in attached} != {column, label}
            or not slot.cell.plain_span or not _VALUE.fullmatch(text[slice(*slot.cell.span)])):
        return None
    return slot, attached


def measurement_intersection(text, spans, plan, expired):
    """Require one exact named entity and one unit-bearing field on opposite axes."""
    subject = _measurement_subject(plan, text[:spans[0][0]])
    if not subject:
        return None
    entity, field, unit, publisher = subject
    tables = source_tables(text, _literal_parser(), _PROTECTED_TEX)
    if not tables or [table.span for table in tables] != [tuple(span) for span in spans]:
        return None
    found = None
    for table in tables:
        if expired() or not table.rows or table.withheld or table.quoted:
            return None
        names, fields, other_fields = [], [], False
        for row in table.rows:
            other_fields |= row.group[0] == "tfoot"
            for cell in row.cells:
                if not cell.header:
                    continue
                label = normalize("NFC", cell.text)
                value = label.replace(" ", "")
                other_fields |= bool(_EXTRA_FIELD.fullmatch(value.partition("(")[0]))
                if len(value) >= 2 and entity in {value, value + "의"}:
                    names.append(cell)
                if _field_unit(label, field) == unit:
                    fields.append(cell)
        if not names or not fields:
            continue
        if found or other_fields or len(names) != 1 or len(fields) != 1:
            return None
        if table.caption and _field_unit(normalize("NFC", table.caption.text), field) not in {None, unit}:
            return None
        headers = sorted((names[0], fields[0]), key=lambda c: c.scope)
        if [h.scope for h in headers] != ["col", "row"] or not all(h.plain_span for h in headers):
            return None
        pair = _intersection(table, *headers, text)
        if pair is None:
            return None
        found = (table, *pair, publisher)
    return found


_REVISION = re.compile(
    r"정정|수정|무효|취소|철회|폐기|오류|오기(?:재|입|로|된|[\s.]|$)|오탈자|오표기|"
    r"잘못|사용\s*(?:금지|불가|하지)|유효하지|틀렸|바로잡|변경"
)
_MEASURE = re.compile(r"값|수치|측정치|자료|데이터|통계|인쇄|표기|기재|무효|폐기|철회|\d")
_TABLE_REFERENCE = re.compile(
    r"(?<!\w)(?:(?:이|본|위|아래|해당)\s*표(?:의|는|가|를)?(?!\w)|표\s*전체|모든\s*(?:값|수치|지점))"
)
_BASIS = re.compile(rf"(?<!\w)({_TOKEN})\s*(?:기준|단위|로\s*(?:표기|계산|기재))")


def _axis_label(name):
    # Permit spaces within Korean fields and particles after a complete name.
    return re.compile(r"(?<!\w)" + r" *".join(map(re.escape, name.replace(" ", "")))
                      + r"(?:의|은|는|이|가|을|를|도|만|에서|와|과)?(?!\w)")


def _measurement_revision(text, table, headers, context):
    # Look one paragraph beyond a date or notice line, never through another
    # table. Keep decimals intact and do not join unrelated announcements.
    end = table.span[1]
    following = text[end:end + 1000].partition("<table")[0].partition("\n#")[0]
    lines = [line for line in following.splitlines() if line.strip()][:2]
    context = normalize("NFC", "\n".join([context, *lines]))
    if not (_REVISION.search(context) or _BASIS.search(context)):
        return False
    field, entity = sorted((h.cell for h in headers), key=lambda c: "(" not in c.text)
    name = _FIELD.fullmatch(normalize("NFC", field.text))
    field_label = _axis_label(name[1])
    entity_label = _axis_label(normalize("NFC", entity.text))
    unit = _UNITS[name[2]]
    compact = context.replace(" ", "")
    other_labels = {
        (cell.scope, label)
        for row in table.rows for cell in row.cells
        if cell.header and cell not in (field, entity)
        and 2 <= len(label := normalize("NFC", cell.text.partition("(")[0]).strip()) <= 80
        and label.replace(" ", "") in compact
    }
    for sentence in re.split(r"\n|[!?。]|\.(?!\d)", context):
        changed_unit = any(_UNITS[m[1]] != unit for m in _BASIS.finditer(sentence))
        if not changed_unit and not _REVISION.search(sentence):
            continue
        table_wide = _TABLE_REFERENCE.search(sentence)
        named_field = field_label.search(sentence)
        named_entity = entity_label.search(sentence)
        if not (named_field or named_entity or table_wide):
            continue
        # A named field may refer only to another region and vice versa.
        if any(((scope == field.scope and not named_field) or (scope == entity.scope and not named_entity))
               and _axis_label(label).search(sentence) for scope, label in other_labels):
            continue
        if changed_unit or named_field or _MEASURE.search(sentence):
            return True
    return False


def unresolved_condition(text, table, headers, note, heading_path, publisher):
    """Do not detach a number from a denial, competing unit or unresolved note."""
    context = table_context_text(text, table, heading_path, note=note)
    if (_QUALIFIER.search(context) or _UNIT_DECLARATION.search(context)
            or conflicting_publisher(context, publisher)
            or _measurement_revision(text, table, headers, context)):
        return True
    if note:
        labels = {h.cell for h in headers}
        body = text[slice(*note[0])]
        if _UNIT_DECLARATION.search(body) or conflicting_publisher(body, publisher):
            return True
        return any(c.header and c not in labels and mentions_label(body, c.text.partition("(")[0])
                   for row in table.rows for c in row.cells)
    return False
