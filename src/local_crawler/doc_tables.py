"""Table rows with the headers, units and notes that they need to be read correctly."""

from __future__ import annotations

from dataclasses import replace
import re
import unicodedata
from urllib.parse import urlsplit

from ._korean_table_grounding import asks_for_annual_record
from ._preserved_table import MEASUREMENT_CUE, TABLE_NOTICE, measurement_intersection, unresolved_condition
from ._query_scope import academic_year_key
from ._section_notes import (
    adjacent_note, ambiguous_table_context, compatible_note, scoped_pipe_table, table_note, table_unit_span,
)
from ._section_scope import source_labels
from ._table_focus import (
    TableFocus, bare_number_row, has_text_values, needs_binding, qualified_measurement, table_context_text,
)
from ._table_source import source_tables
from .doc_scopes import _ATX_LABEL, _PROSE_LABELS, _heading_scopes, _scope_observations
from .doc_sections import _HTML_TABLE, _TableSection, _blocks, _protected_blocks, _sha
from .doc_terms import _matching_tokens
from .korean_match import AUXILIARY_WEIGHT
from .query_intent import (
    PreparedText, _PROTECTED_TEX, _VERSION_PATH, _exclusions, _literal_parser, _must_match_term, _required_evidence,
    matched_query_terms, ordinal_history_question, ordinal_history_term,
)

_TABLE_LABEL = re.compile(
    r"""<(th|td|caption)(?:\s+(?:scope|headers|id|colspan|rowspan)=(?:"[\w -]+"|'[\w -]+'|[\w-]+))*"""
    r"\s*>[^<>]*</\1>", re.I,
)
_TABLE_HEADER_ROW = re.compile(r"<tr\s*>\s*(?:" + _TABLE_LABEL.pattern + r"\s*)+</tr>", re.I)


def _column_ranges(markdown, columns, limit):
    """Read contiguous header fragments without crossing the omitted reference column."""
    result = []
    previous = None
    for slot in columns:
        cell = slot.cell
        start, end = cell.span
        pipe = cell.span == cell.plain_span
        if not pipe and (end - start > limit or not _TABLE_LABEL.fullmatch(markdown[start:end])):
            start, end = cell.quote_span
        if (previous and previous.right == slot.left
                and re.fullmatch(r"[ \t]*\|[ \t]*" if pipe else r"\s*", markdown[result[-1][1]:start])):
            result[-1] = result[-1][0], end
        else:
            result.append((start, end))
        previous = slot
    return result


def _table_context(table, row, span, owners, headers, keys, markdown, heading, maximum,
                   note=None, scope=None, unit=None, unit_line=None, columns=(), record=None):
    """Keep explanatory labels separately readable at their original coordinates."""
    cell_excerpt = span != row.span
    references = {}
    readable = set()
    limit = min(maximum, 4000)
    if heading and heading[1] - heading[0] > limit:
        return None

    def label_ref(label, kind):
        ref = label.span
        if label.quote_span:
            # Include the exact field name or unit with an isolated cell. Don't
            # expose an unrelated link destination or arbitrary tag attributes.
            if ref[1] - ref[0] > limit or not _TABLE_LABEL.fullmatch(markdown[slice(*ref)]):
                ref = label.quote_span
            readable.add(ref)
        references[ref] = kind

    attached = {slot.cell.span for slot in headers}
    fragments = _column_ranges(markdown, columns, limit)
    header_source = {}
    if fragments:
        header = columns[0].row.span
        header_source = {"row_char_range": list(header), "row_text_sha256": _sha(markdown[slice(*header)])}
    for ref in fragments:
        references[ref] = "header_row"
        readable.add(ref)
    for slot in headers:
        if slot in columns:
            continue
        if slot.row.span == row.span and not cell_excerpt:
            continue
        if slot.row.span in references:
            continue
        if (slot.row.available and not cell_excerpt
                and slot.row.span[1] - slot.row.span[0] <= limit
                and all(cell.span in attached for cell in slot.row.cells)):
            block = markdown[slice(*slot.row.span)]
            if ((block.lstrip().startswith("|") or _TABLE_HEADER_ROW.fullmatch(block))
                    and all(cell.quote_span for cell in slot.row.cells)):
                kind = "header_row" if slot.row.header else "explicit_header_row"
                references[slot.row.span] = kind
                readable.add(slot.row.span)
                continue
        row_label = not slot.row.header and slot.cell.scope in {"", "row", "rowgroup"}
        label_ref(slot.cell, "row_label_cell" if row_label else "header_cell")
    for slot in (*owners, *keys):
        if cell_excerpt:
            label_ref(slot.cell, "row_label_cell")
        else:
            if not slot.row.available:
                return None
            references[slot.row.span] = "rowspan_owner"
    if table.caption:
        label_ref(table.caption, "caption")
    if unit:
        label_ref(unit, "unit_cell")
    if unit_line:
        references[unit_line] = "unit"
        readable.add(unit_line)
    if heading:
        references[heading] = "heading"
        if not re.search(r"[\[\]<>|\x60]|https?://", markdown[slice(*heading)]):
            readable.add(heading)
    if note:
        footnote, cell, *kind = note
        labels = [table.caption, *(slot.cell for slot in (*headers, *keys))] if cell_excerpt else ()
        # A single row's unmarked condition is still in scope when the other
        # cells are all included as labels for its sole value.
        if (cell_excerpt and cell == row.span
                and all(c.span == span or c is unit or c in labels for c in row.cells)):
            cell = span
        if span[0] <= cell[0] < cell[1] <= span[1] and compatible_note(markdown, footnote, scope, labels):
            references[footnote] = kind[0] if kind else "footnote"
            readable.add(footnote)
    for kind in ("column_note_label", "column_note"):
        if record and kind in record:
            ref = tuple(record[kind]["char_range"])
            if not table.span[0] <= ref[0] < ref[1] <= table.span[1]:
                return None
            references[ref] = kind
            readable.add(ref)
    if (len(references) > 8 or any(start >= end for start, end in references)
            or sum(end - start for start, end in references) > limit):
        return None
    evidence = {"table_char_range": list(table.span),
                "row_text_sha256": _sha(markdown[slice(*row.span)]),
                "context": [{"kind": kind, "char_range": list(ref), "text_sha256": _sha(markdown[slice(*ref)]),
                             **(header_source if ref in fragments else {}),
                             **({"text": markdown[slice(*ref)]} if kind == "footnote" or ref in readable else {})}
                            for ref, kind in sorted(references.items())]}
    if cell_excerpt:
        evidence.update(row_char_range=list(row.span), cell_text_sha256=_sha(markdown[slice(*span)]))
    return evidence


def _table_scope(label, requested, markdown, source):
    if not requested:
        return {}
    if label.plain_span is None:
        return None if _scope_observations(label.text, requested, 0, source) else {}
    start, end = label.plain_span
    return _scope_observations(markdown[start:end], requested, start, source)


def _merge_table_scope(destination, source):
    for kind, values in source.items():
        destination.setdefault(kind, {}).update(values)


def _cell_scope(slot, attached, requested, markdown):
    direct = _table_scope(slot.cell, requested, markdown, "table_cell")
    if direct is None:
        return None
    scope, coverage = {}, {}
    _merge_table_scope(scope, direct)
    for header, bounds in attached.items():
        if not header.cell.available:
            return None
        if not header.cell.header:
            continue
        observed = _table_scope(header.cell, requested, markdown, "table_header_cell")
        if observed is None:
            return None
        _merge_table_scope(scope, observed)
        if slot.cell.colspan > 1:
            left, right = bounds or (slot.left, slot.right)
            for kind in observed.keys() - direct.keys():
                coverage.setdefault(kind, set()).update(range(max(left, slot.left), min(right, slot.right)))
    if any(len(columns) != slot.cell.colspan for columns in coverage.values()):
        return None
    return scope


def _table_fit(scope, requested):
    return (all(kind not in scope or len(scope[kind]) == 1 and values.intersection(scope[kind])
                for kind, values in requested.items())
            and all(kind not in requested or kind in scope for kind in ("title", "institution")))


def _table_label_text(cells):
    return "\n\x00\n".join(cell.text for cell in cells if cell.text)


def _table_row_labels(units, slot, shared, observed, conflicts, requested, markdown):
    """A shared label must have its own source cell outside the competing values."""
    direct, keys = {}, []
    for label, (_, local) in units.items():
        if label.left >= slot.left or conflicts.intersection(local):
            continue
        own = _table_scope(label.cell, requested, markdown, "table_cell") or {}
        chosen = {kind: values for kind, values in own.items()
                  if kind in shared and kind not in observed and values.keys() == shared[kind].keys()}
        if chosen:
            direct.update(chosen)
            keys.append(label)
    return direct, keys


def _table_heading(markdown, section, excluded):
    if not section.heading_path:
        return None
    first_end = markdown.find("\n", section.start, section.end)
    if first_end < 0:
        first_end = section.end
    end = first_end
    if not _ATX_LABEL.match(markdown[section.start:first_end]):
        next_end = markdown.find("\n", first_end + 1, section.end)
        end = section.end if next_end < 0 else next_end
        if not re.fullmatch(r" {0,3}(?:={3,}|-{3,})\s*", markdown[first_end + 1:end]):
            return None
    if any(a < end and b > section.start for a, b in excluded):
        return None
    return section.start, end - int(markdown[end - 1:end] == "\r")


def _table_topic(table, markdown, heading, terms, plan, unit_line=None):
    """Short values can be named by the table's own immediately attached label."""
    if not terms:
        return ""
    labels = []
    if table.caption and table.caption.plain_span is not None:
        labels.append(table.caption.text)
    before = unit_line[0] if unit_line else table.span[0]
    if heading and not markdown[heading[1]:before].strip():
        label = markdown[slice(*heading)]
        if not re.search(r"[\[\]<>|\x60]|https?://", label):
            labels.append(label)
    return next((label for label in labels
                 if terms.issubset(matched_query_terms(label, plan, terms))), "")


def _competing_headers(headers, requested):
    """Do not promote a whole row using labels from incompatible columns."""
    missing = _PROSE_LABELS.difference(requested)
    seen = {}
    for header in headers:
        for kind, value, _ in source_labels(header.cell.text, missing):
            if seen.setdefault(kind, value) != value:
                return True
    return False


def _preserved_window(page, indexed, ranges, requested, plan, maximum, expired):

    markdown, spans = page["markdown"], page["preserved_table_ranges"]
    managed = {tuple(span) for span in spans}
    unavailable = (), managed, (spans[0][0], "table_row_context_unavailable")
    directory = page.get("table_navigation_end", 0)    # a flattened menu is not an instruction list
    if requested or expired() or any(markdown[directory:end].strip() for _, end in ranges):
        return unavailable
    result = measurement_intersection(markdown, spans, plan, expired)
    if not result:
        return unavailable
    table, slot, headers, publisher = result
    start, end = slot.cell.span
    parent = next((s for s in indexed if s.start <= table.span[0] < table.span[1] <= s.end), None)
    if not parent or end - start > maximum:
        return unavailable
    heading = _table_heading(markdown, parent, ranges)
    note = table_note(markdown, table)
    if adjacent_note(markdown, table.span[1], len(markdown)):
        if not note or note[1] != slot.cell.span:
            return unavailable
        managed.add(note[0])
    headings = (page.get("title") or "", *parent.heading_path)
    if unresolved_condition(markdown, table, headers, note, headings, publisher):
        return unavailable
    context = _table_context(table, slot.row, slot.cell.span, (), headers, (), markdown,
                             heading, maximum - (end - start), note, {})
    if (not context or not qualified_measurement(slot.cell.text, context["context"])
            or note and not any(item["kind"] == "footnote" for item in context["context"])
            or any("text" not in item for item in context["context"])):
        return unavailable
    labels = _table_label_text((slot.cell, *(h.cell for h in headers)))
    view = PreparedText(labels)
    if not all(_required_evidence(view, _must_match_term(t), plan)
               for t in (*plan.must_include, *plan.context_terms)):
        return unavailable
    if plan.exclude_terms and _exclusions(
            "\n".join([labels, *(part["text"] for part in context["context"])]), plan)[0]:
        return unavailable
    # The two explicit header links supply the same local proximity as a
    # nearby mention, without counting terms in a catalogue-like caption.
    row = _TableSection(start, end, parent.heading_path, view.positive, 0, 1, (),
                        table.span, 1.0, context)
    if not plan.navigation_requested and (prefix := page.get("table_navigation_end")):
        managed.add((0, prefix))
    return [row], managed, None


def _table_windows(markdown, indexed, ranges, requested, page, plan, terms, auxiliary, maximum, expired,
                   roles=None, *, record=None, missing_note=False):
    """Score local visible rows while retaining separate original coordinates."""

    tables = source_tables(markdown, _literal_parser(), _PROTECTED_TEX) if _HTML_TABLE.search(markdown) else ()
    if tables is None:
        return (), {(0, len(markdown))}, (0, "table_row_context_unavailable")
    history = (ordinal_history_question(plan, str(page.get("title") or ""))
               if tables and not requested and page.get("content_kind") != "collection_record" else None)
    history_rows, history_tables = set(), set()
    if history:
        field = re.compile(rf"(?:주요 ?)?{history['field']}")
        for table in tables:
            if table.caption and history["field"] in unicodedata.normalize("NFC", table.caption.text):
                history_tables.add(table.span)
            for row in table.rows:
                if any(c.header and field.fullmatch(unicodedata.normalize("NFC", c.text)) for c in row.cells):
                    history_rows.add(row.span)
                    history_tables.add(table.span)
    if (page.get("quality", {}).get("complex_tables")
            and MEASUREMENT_CUE.search(unicodedata.normalize("NFC", plan.raw_query))):
        if page.get("preserved_table_ranges") and page.get("representation") == "html-extracted":
            return _preserved_window(page, indexed, ranges, requested, plan, maximum, expired)
        fences = set() if tables else {(a, b) for a, b, kind in _protected_blocks(markdown)[0]
                  if kind == "code" and markdown[max(0, a - len(TABLE_NOTICE)):a] == TABLE_NOTICE}
        if fences:
            return (), fences, (min(fences)[0], "table_row_context_unavailable")
    if "|" in markdown:
        pipe_tables = []
        for section in indexed:
            if expired():
                break
            if not section.table_count:
                continue
            for start, end in _blocks(markdown, section.start, section.end):
                bound = record and start == record["table_char_range"][0]
                if table := scoped_pipe_table(markdown, start, end, requested, terms, plan, bound=bound,
                                             lookup=bool(bound and record.get("lookup_columns"))):
                    pipe_tables.append(table)
        tables = [*tables, *pipe_tables]
    if not tables:
        # The legacy index can still identify an oversized protected block
        # when the exact parser cannot bind a complete, rendered source row.
        oversized = next(((left, right) for left, right, kind in _protected_blocks(markdown)[0]
                          if kind == "table" and right - left > maximum), None)
        return ((), {oversized}, (oversized[0], "oversized_protected_block")) if oversized else ((), (), None)
    annual = asks_for_annual_record(plan.raw_query)
    if record:
        # A Markdown block can include its terminal newline. Use precisely
        # the span parsed by the document reader, never trim a cell.
        left, right = record["table_char_range"]
        tables = [replace(t, span=(left, right)) if t.span[0] == left and t.span[1] >= right
                  and not markdown[right:t.span[1]].strip("\r\n") else t for t in tables]
    local_record = record and (record.get("lookup_columns") or record.get("multiple_tables")
                               or record.get("footnote") or record.get("adjacent_text")
                               or markdown[right:right + 33].lstrip().startswith(("※", "†", "‡"))
                               or record.get("unit") or record.get("heading"))
    notes = {table.span: note for table in tables
             if (note := table_note(markdown, table, reserve_marked=annual))}
    blocked = {t.span for t in tables if missing_note and re.search(r"\d[※†‡]", markdown[slice(*t.span)])}
    managed = blocked | {table.span for table in tables if (local_record or table.span[1] - table.span[0] > maximum
                           or table.withheld or requested or plan.must_include or table.span in notes
                           or needs_binding(table, terms, plan))}
    if not managed:
        return (), (), None
    candidates = []
    unavailable = None
    required = tuple(_must_match_term(term) for term in plan.must_include)
    scope_values = {value for values in requested.values() for value in values}
    topic_terms = {term for term in terms if term not in scope_values
                   and not _scope_observations(term, requested, 0, "table_cell")}
    headings = list(_heading_scopes(markdown, indexed, requested, ranges, roles)) if requested else [{}] * len(indexed)
    version = _VERSION_PATH.search(urlsplit(page.get("final_url") or page["url"]).path)
    if version and "version" in requested and version[1] not in requested["version"]:
        return (), managed, None
    for table in tables:
        if expired():
            break
        if (table.span not in managed or requested and table.quoted
                or any(a < table.span[1] and b > table.span[0] for a, b in ranges)):
            continue
        if table.span in blocked:
            unavailable = unavailable or (table.span[0], "table_row_context_unavailable")
            continue
        if record and (list(table.span) != record["table_char_range"]
                       or _sha(markdown[slice(*table.span)]) != record["table_text_sha256"]):
            continue
        parent = next(((section, scope) for section, scope in zip(indexed, headings, strict=True)
                       if section.start <= table.span[0] < table.span[1] <= section.end), None)
        layout = table.layout() if parent is not None and table.rows and table.withheld != (table.span,) else None
        caption = _table_scope(table.caption, requested, markdown, "table_caption") if table.caption else {}
        hint = (table.span[0], "table_row_context_unavailable")
        if layout is None or caption is None:
            unavailable = unavailable or hint
            continue
        section, inherited = parent
        heading = _table_heading(markdown, section, ranges)
        unit_line = table_unit_span(markdown, table.span[0], section.start)
        if unit_line and any(a < unit_line[1] and b > unit_line[0] for a, b in ranges):
            unit_line = None
        if annual and ambiguous_table_context(markdown, *table.span, table.caption, unit_line):
            unavailable = unavailable or hint
            continue
        topic = _table_topic(table, markdown, heading, topic_terms, plan, unit_line) if requested else ""
        note = notes.get(table.span)
        if record and "footnote" in record:
            note = tuple(record["footnote"]["char_range"]), tuple(record["cell_char_range"])
        elif record and "adjacent_text" in record:
            note = tuple(record["adjacent_text"]["char_range"]), tuple(record["cell_char_range"]), "adjacent_text"
        if note and not any(a < note[0][1] and b > note[0][0] for a, b in ranges):
            managed.add(note[0])
        else:
            note = None
        note_span = note[0] if note else None
        first_candidate = len(candidates)
        incomplete = False
        focused_unmatched = False
        base = {**inherited, **caption}
        label = markdown[slice(*heading)] if heading else ""
        if re.search(r"[\[\]<>|\x60]|https?://", label):
            label = ""
        before = unit_line[0] if unit_line else table.span[0]
        lead = markdown[max(heading[1], before - 1000):before].strip() if label else ""
        if lead and re.search(r"[\[\]<>|\x60]|https?://", lead):
            lead = "\x00"
        bound_note = record and "footnote" in record
        nearby = record and "adjacent_text" in record
        focus = TableFocus(layout, table, label, lead, topic_terms, plan, markdown[slice(*note[0])] if note else "",
                           markdown[slice(*unit_line)] if unit_line else "", location=record)
        # Only an authored HTML row with its own label and a single value
        # can support this reading. Do not fall back to all sibling fields.
        history_table = table.span in history_tables
        if bound_note:
            focus.requires_note = True
        elif focus.active and not nearby:
            note = focus.resolve_note(layout, note)
        if focus.missing_note or focus.requires_note and not note:
            unavailable = unavailable or hint
            continue
        if version and "version" in requested and "version" not in base:
            base["version"] = {version[1]: {"kind": "version", "value": version[1],
                "source": "captured_url", "url": page.get("final_url") or page["url"]}}
        for row, actual, owners in layout.rows:
            if expired():
                break
            if row.header or record and list(row.span) != record["row_char_range"]:
                continue
            if focus.requires_note and not row.span[0] <= note[1][0] < note[1][1] <= row.span[1]:
                continue
            row_view = PreparedText(_table_label_text(slot.cell for slot in actual))
            row_hits = terms.intersection(_matching_tokens(row_view.positive, terms, auxiliary, plan=plan)[0])
            if not row_hits and not topic and not focus.active:
                continue
            if not row.available or len(actual) + len(owners) > 128:
                unavailable = unavailable or hint
                continue
            units, headers, row_scope = {}, {}, {}
            for slot in (*owners, *actual):
                # A scoped TH describes other cells, not a separate value.
                if slot.cell.header:
                    continue
                attached = layout.applicable(slot)
                observed = _cell_scope(slot, attached, requested, markdown) if attached is not None else None
                if observed is None:
                    incomplete = True
                    break
                units[slot] = attached, observed
                headers.update(attached)
                _merge_table_scope(row_scope, observed)
            else:
                conflict = {kind for kind, values in row_scope.items() if len(values) > 1}
                # Distinct fields can share the same year. A topic named only
                # by one column does not authorize quoting its neighbors.
                needs_topic = bool(requested and topic_terms and not row_hits.intersection(topic_terms))
                focused = focus.isolate(row_hits, len(units) > 1)
                history_term = None
                if history_table:
                    if (len(history_rows) != 1 or row.span not in history_rows or not row_hits
                            or owners or len(actual) != 2 or len(units) != 1 or len(headers) != 1
                            or actual[0] not in headers or actual[0].cell.scope != "row"
                            or not actual[0].cell.plain_span or table.quoted or table.withheld
                            or not table.caption or not table.caption.quote_span or table.span in notes or unit_line
                            or any(s.cell.colspan != 1 or s.cell.rowspan != 1 for s in actual)
                            or not focus.matches_field(actual[1], headers, ())
                            or re.search(r"<(?!/?(?:tr|th|td|div|p|br)\b)", markdown[slice(*row.span)], re.I)):
                        continue
                    context = table_context_text(markdown, table, section.heading_path, section_start=section.start)
                    history_term = ordinal_history_term(history, actual[1].cell.text, context)
                    if not history_term:
                        continue
                    focused = False
                if bare_number_row(actual, headers, topic_terms.intersection(row_hits)):
                    continue
                if requested and (needs_topic or required) and _competing_headers(headers, requested):
                    unavailable = unavailable or hint
                    continue
                if not conflict and not focused:
                    if needs_topic and not topic:
                        continue
                    scope = {**base, **row_scope}
                    if not _table_fit(scope, requested):
                        continue
                    if row.span[1] - row.span[0] > maximum:
                        unavailable = unavailable or (table.span[0], "oversized_protected_block")
                        continue
                    context = None
                    # A leading row heading has its own column name. Display
                    # that name only when it does not displace any other label.
                    if (focus.keep_record and not owners and actual and actual[0].cell.header
                            and actual[0].cell.colspan == 1):
                        axis = layout.applicable(actual[0])
                        if axis and all(h in layout.columns and h.cell.available and h.cell.quote_span
                                        and h.left == 0 and h.right == 1 for h in axis):
                            context = _table_context(table, row, row.span, owners, {**headers, **axis}, (),
                                                     markdown, heading, maximum, note, scope, unit_line=unit_line)
                    if context is None:
                        context = _table_context(table, row, row.span, owners, headers, (), markdown, heading,
                                                 maximum, note, scope, unit_line=unit_line)
                    if context is None or focus.requires_note and not any(
                            part["kind"] == "footnote" for part in context["context"]):
                        incomplete = True
                        unavailable = unavailable or hint
                        continue
                    if required or needs_topic:
                        labels = _table_label_text(slot.cell for slot in dict.fromkeys(
                            (*owners, *actual, *headers)))
                        scoped_view = PreparedText(labels)
                        if required and requested and not all(
                                _required_evidence(scoped_view, term, plan) for term in required):
                            continue
                        if needs_topic:
                            if not units or not row_scope or requested.keys() - scope.keys():
                                continue
                            row_view = PreparedText(labels + "\n\x00\n" + topic)
                    evidence = tuple(item for kind in requested for item in scope.get(kind, {}).values())
                    weight = sum(_required_evidence(row_view, term, plan) for term in required)
                    candidates.append(_TableSection(*row.span, section.heading_path, row_view.positive,
                        0, 1, evidence, table.span, AUXILIARY_WEIGHT if history_term else 2.5 * weight,
                        context, history_term))
                    continue

                # A row containing independently scoped values cannot serve as a
                # single quotation. Keep only cells with a resolved scope on
                # every conflicting axis, and keep labels in separate ranges.
                shared = {kind: values for kind, values in row_scope.items() if kind not in conflict}
                found = False
                for slot in actual:
                    if slot not in units:
                        continue
                    attached, observed = units[slot]
                    context_headers = attached
                    if not conflict <= observed.keys():
                        continue
                    start, end = slot.cell.span
                    if focused:
                        # A date or organization in an unrelated TD never
                        # overrides the caption on a field selected by name.
                        keys = focus.row_key(slot, attached)
                        if not focus.match(slot, attached, keys):
                            continue
                        source = "table_header_cell" if keys and keys[0].cell.header else "table_cell"
                        direct = _table_scope(keys[0].cell, requested, markdown, source) if keys else {}
                        if focus.year_header and "academic_year" in requested:
                            # A labeled academic-year key is more specific than the H1.
                            if not keys or direct is None or keys[0].cell.plain_span is None:
                                unavailable = unavailable or hint
                                continue
                            key = keys[0].cell
                            if year := academic_year_key(markdown[slice(*key.plain_span)]):
                                direct["academic_year"] = {year: {
                                    "kind": "academic_year", "value": year, "source": source,
                                    "char_range": [key.plain_span[0], key.plain_span[0] + len(year)],
                                }}
                            if ("academic_year" not in direct or "academic_year" in observed
                                    and observed["academic_year"].keys() != direct["academic_year"].keys()):
                                unavailable = unavailable or hint
                                continue
                            context_headers = (*attached, focus.year_header)
                        if direct is None or any(not values.keys() <= caption[kind].keys()
                                for kind, values in {**direct, **observed}.items() if kind in caption):
                            unavailable = unavailable or hint
                            continue
                    else:
                        if not _table_fit({**base, **shared, **observed}, requested):
                            continue
                        direct, keys = _table_row_labels(units, slot, shared, observed, conflict, requested, markdown)
                        if any(kind not in observed and kind not in direct and kind not in base for kind in shared):
                            continue
                        # A heading can name the subject while only the columns
                        # carry a requested year. Keep the non-scope row key too.
                        for key in focus.row_key(slot, attached):
                            if key not in keys and key in units and not conflict.intersection(units[key][1]):
                                keys.append(key)
                    scope = {**base, **direct, **observed}
                    if not _table_fit(scope, requested) or focused and requested.keys() - scope.keys():
                        continue
                    if end - start > maximum:
                        unavailable = unavailable or (table.span[0], "oversized_protected_block")
                        continue
                    if not slot.cell.text.strip("\x00 \t\r\n"):
                        continue
                    if (keys and focus.key_header and focus.key_header not in context_headers
                            and focus.keys.get(row.span) in keys):
                        context_headers = (*context_headers, focus.key_header)
                    fields = focus.context_labels(slot, context_headers, keys, units)
                    if fields is None:
                        incomplete = True
                        unavailable = unavailable or hint
                        continue
                    context_headers, unit = fields
                    field_cells = [label.cell for label in (*context_headers, *keys)]
                    if unit:
                        field_cells.append(unit)
                    labels = _table_label_text((slot.cell, *field_cells))
                    view = PreparedText(labels)
                    if required and not all(_required_evidence(view, term, plan) for term in required):
                        continue
                    if focused:
                        view = PreparedText(labels + "\n\x00\n" + focus.context)
                    elif not (topic_terms or terms).intersection(
                            _matching_tokens(view.positive, terms, auxiliary, plan=plan)[0]):
                        if not topic or not attached or requested.keys() - scope.keys():
                            continue
                        view = PreparedText(labels + "\n\x00\n" + topic)
                    context = _table_context(table, row, slot.cell.span, (), context_headers, keys,
                                             markdown, heading, maximum, note, scope, unit, unit_line,
                                             columns=focus.measurement.columns if focus.measurement else (),
                                             record=record)
                    if (context is None or not qualified_measurement(slot.cell.text, context["context"])
                            or focus.requires_note and not any(p["kind"] == "footnote" for p in context["context"])):
                        incomplete = True
                        unavailable = unavailable or hint
                        continue
                    if plan.exclude_terms and _exclusions("\n".join([
                            labels, *(p["text"] for p in context["context"] if "text" in p)]), plan)[0]:
                        incomplete = True
                        continue
                    evidence = tuple(item for kind in requested for item in scope.get(kind, {}).values())
                    candidates.append(_TableSection(start, end, section.heading_path, view.positive,
                        0, 1, evidence, table.span, 2.5 * len(required), context))
                    found = True
                if found or focused:
                    if focused and not found and row_hits:
                        focused_unmatched = True
                    continue
            unavailable = unavailable or hint
        note_kept_together = (
            note_span is not None
            and section.start <= min(table.span[0], note_span[0])
            and max(table.span[1], note_span[1]) <= section.end
            and section.end - section.start <= maximum
            and not any(a < section.end and b > section.start for a, b in ranges)
            and not any(span not in (table.span, note_span)
                        and span[0] < section.end and span[1] > section.start
                        for span in managed)
        )
        note_excluded = bool(
            plan.exclude_terms and note_span is not None
            and _exclusions(markdown[slice(*note_span)], plan)[0]
        )
        if (not record and not requested and not history_table and not incomplete and len(candidates) == first_candidate
                and not table.withheld and table.span[1] - table.span[0] <= maximum and has_text_values(table)
                and (table.span not in notes or (note_kept_together and not note_excluded))):
            # No cell could be bound on its own, e.g. the subject is named only
            # by the document heading. Without a requested scope to enforce,
            # keep a labeled table whole in its section instead of masking it
            # out. Only release an attached footnote when the entire enclosing
            # section fits in one window without competing exclusions or spans.
            managed.discard(table.span)
            if note_span is not None:
                managed.discard(note_span)
        elif (not record and not requested and not history_table and len(candidates) == first_candidate
              and (focused_unmatched or note_excluded) and (table.span in notes or note_span is not None)):
            unavailable = unavailable or hint
    if record:
        for candidate in candidates:
            candidate.table_evidence.update(table_index=record["table_index"],
                                            table_text_sha256=record["table_text_sha256"])
            if value := record.get("value_char_range"):
                candidate.table_evidence.update(value_char_range=value, value_text_sha256=record["value_text_sha256"])
    return candidates, managed, unavailable
