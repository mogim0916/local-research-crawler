"""One ranking of the sections of all pages that were read. No source text is modified."""

from __future__ import annotations

from collections import Counter
import copy
from dataclasses import replace
from itertools import chain
import math
import re
import time

from ._korean_programs import has_program_notice, program_entry, program_request
from ._prose_evidence import author_lead, author_query_title, heading_lead, prose_start
from ._section_notes import bind_note_headings
from ._section_scope import comparison_pairs, matches_pair, requested_roles, sibling_roles
from .doc_passages import (
    _ClippedHeadingFallback, _HeadingFallback, _excerpt, _incomplete_schedule, _independent_prose, _passage_rows,
    _prefer_korean_prose, _record_description, _reference_section, _schedule_passage, _scope_windows,
    _supported_prose, _unconfirmed_scope_fallback_rows,
)
from .doc_scopes import _heading_scopes, _opposed_parent, _prefix_fits
from .doc_sections import (
    Section, _DependentSection, _HEADING_ONLY, _HTML_TABLE, _ProseSection, _ScopedSection, _TableSection, _blocks,
    _excluded_ranges, _index_sections_full, _indexed_text, _protected_blocks, _repeated_heading_starts, _sha,
)
from .doc_tables import _table_windows
from .document_formats import is_pdf_extraction
from .doc_terms import _TOKEN, _matching_tokens, _quoted_identifiers, _ranking_tokens
from .korean_match import auxiliary_matches, auxiliary_terms
from .query_intent import (
    PreparedText, _allowed_sense_negation_spans, build_query_plan, evaluate_document_alignment, inline_api_evidence,
    positive_index_text, requested_section_scope, section_alignment,
)

ADMISSION_QUERY_ALIASES = {"모집요강": ("모집안내", "모집 안내")}
_ADMISSION_YEAR_RE = re.compile(r"(?:20\d{2}(?:학년도|년도|년)?|학년도|년도)")
_ACADEMIC_YEAR_RE = re.compile(r"20\d{2}(?=\s*학년도)")
_SCOPED_NONBODY = re.compile(
    r"<(?P<tag>nav|footer|aside)\b[^>]*>[\s\S]*?</(?P=tag)\s*>"
    r"|<(?P<hidden>[a-z][\w:-]*)\b[^>]*(?:\shidden\b|aria-hidden\s*=\s*['\"]?true|"
    r"display\s*:\s*none|visibility\s*:\s*hidden)"
    r"[^>]*>[\s\S]*?</(?P=hidden)\s*>", re.I,
)


def select_sections(loaded, query, *, indexes, archived=False, max_sections=6, max_chars_per_section=4000,
                    plan=None, admission_alias=False, enforce_alignment=True, precomputed_alignments=None,
                    deadline=None):
    """Rank one shared section corpus without modifying any source text."""
    plan = plan or build_query_plan(query, scoped=True,
        aliases=ADMISSION_QUERY_ALIASES if admission_alias else None)
    terms = set(plan.core_terms)
    if admission_alias:
        terms.add("모집안내")
    relevant_terms = {term for term in terms if not _ADMISSION_YEAR_RE.fullmatch(term)} if admission_alias else terms
    auxiliary = auxiliary_terms(query)
    explicit_terms = _quoted_identifiers(query)
    requested_scope = requested_section_scope(plan)
    pairs = comparison_pairs(plan, requested_scope)
    role_hint = requested_roles(plan)
    page_scopes = {}
    warnings, alignments, rejected = [], [], []

    def expired():
        if deadline is not None and time.monotonic() >= deadline:
            if "total_timeout" not in warnings:
                warnings.append("total_timeout")
            return True
        return False

    accepted, document_context = [], {}
    for page in loaded:
        if expired():
            break
        cached = (precomputed_alignments or {}).get(page["url"], {})
        if cached.get("content_sha256") == _sha(page["markdown"]):
            alignment = copy.deepcopy(cached["alignment"])
        else:
            alignment = evaluate_document_alignment(page, plan, expired=expired)
            if expired():
                break
        alignments.append({"url": page["url"], **alignment})
        if enforce_alignment and not alignment["eligible"]:
            rejected.append({"url": page["url"], "title": page.get("title", "")[:600],
                "reason": alignment["reason"], "matched_terms": alignment["matched_terms"],
                "missing_terms": alignment["missing_terms"]})
            continue
        accepted.append(page)
        document_context[page["url"]] = alignment
    loaded = accepted
    verified_pool = any(document_context[page["url"]].get("support_level") in {"strong", "moderate"} for page in loaded)
    sections, corpus, continuation = [], [], None
    # The cached index must be independent of the requested scope. Reuse
    # source coordinates across identical bodies only within this request.
    exclusion_ranges = {}
    scoped_ranges = {}
    managed_tables = {}
    clipped_sentences = {}
    heading_starts = {}
    suppressed = set()
    unconfirmed_scope_pages = set()

    def selection_ranges(markdown):
        if markdown not in exclusion_ranges:
            exclusion_ranges[markdown] = _excluded_ranges(markdown)
        ranges = exclusion_ranges[markdown]
        if not (requested_scope or role_hint) or "<" not in markdown:
            return ranges
        if markdown not in scoped_ranges:
            scoped_ranges[markdown] = sorted(set(ranges).union(
                match.span() for match in _SCOPED_NONBODY.finditer(markdown)))
        return scoped_ranges[markdown]

    for page in loaded:
        if expired():
            break
        if (not requested_scope and enforce_alignment and verified_pool
                and document_context[page["url"]].get("support_level") == "weak_unverified"):
            suppressed.add(page["url"])
            continue
        markdown = page["markdown"]
        key = (page["url"], _sha(markdown))
        indexed = indexes.get(key)
        if indexed is None:
            rows, ranges = _index_sections_full(markdown, exclusion_ranges.get(markdown))
            exclusion_ranges[markdown] = ranges
            indexed = rows, len(ranges)
            indexes.put(key, indexed, 64)
        else:
            indexes.move_to_end(key)
        rows, excluded = indexed[:2]
        if (len(rows) >= 4
                and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
            heading_starts[page["url"]] = _repeated_heading_starts(
                markdown, rows, max_chars_per_section, expired)
            if "total_timeout" in warnings:
                break
        roles = {}
        # If these exact siblings are already disambiguated, let the
        # passage matcher retain explicit discussion under either heading.
        alternatives = document_context[page["url"]].get("alternative_headings", {})
        if role_hint and len(rows) > 1 and not any(
            {other.replace(" ", ""), target.replace(" ", "")} == set(role_hint[0])
            for other, target in alternatives.items()
        ):
            roles = sibling_roles(markdown, rows, role_hint[0], selection_ranges(markdown))
        scope = {**requested_scope, "source_role": role_hint[1]} if roles else requested_scope
        page_scopes[page["url"]] = scope
        pipe_tables = "|" in markdown and any(row.table_count for row in rows)
        if pipe_tables and len(rows) > 1:
            rows = bind_note_headings(markdown, rows, _heading_scopes(
                markdown, rows, scope, selection_ranges(markdown), roles))
        table_rows, table_ranges = (), ()
        if (page.get("content_kind") not in {"plain_text", "metadata_observation"}
                and not is_pdf_extraction(page) and (_HTML_TABLE.search(markdown) or pipe_tables)):
            # An unresolved year/row intersection cannot be replaced by
            # the whole grid or nearby prose scored on the table's terms.
            if document_context[page["url"]].get("table_condition_unbound") == "matrix_scope":
                continue
            ranges = selection_ranges(markdown)
            table_record = document_context[page["url"]].get("table_record")
            missing_note = not table_record and document_context[page["url"]].get("table_condition_unbound") == "footnote"
            table_rows, table_ranges, unavailable = _table_windows(
                markdown, rows, ranges, scope, page, plan,
                relevant_terms, auxiliary, max_chars_per_section, expired, roles,
                record=table_record, missing_note=missing_note)
            if table_ranges:
                managed_tables[page["url"]] = table_ranges
                if not scope:
                    # Do not rank surrounding prose on terms in separately
                    # scored cells or in an exception belonging to another field.
                    masked = sorted([*ranges, *table_ranges])
                    rows = [replace(row, index_text=_indexed_text(markdown, row.start, row.end, masked))
                            for row in rows]
            if unavailable and unavailable[1] == "oversized_protected_block" and unavailable[1] not in warnings:
                warnings.append(unavailable[1])
            if unavailable is not None and continuation is None and not page.get(
                "quality", {}
            ).get("cache_source_revalidation"):
                offset, reason = unavailable
                continuation = {"url": page["url"], "offset": offset,
                                "reason": reason, "limited": True,
                                "reader": "read_archive" if archived else "source_url"}
        if scope:
            is_decision_rescued = document_context[page["url"]].get("reason") == "decision_semantic_alignment"
            hidden_ranges = [*selection_ranges(markdown), *table_ranges]
            scoped = _scope_windows(markdown, rows, hidden_ranges, scope, page,
                                    plan, relevant_terms, auxiliary, max_chars_per_section, expired,
                                    document_context[page["url"]].get("inline_api_references", {}), roles,
                                    clipped=clipped_sentences.setdefault(page["url"], {}))
            if is_decision_rescued:
                scoped = list(scoped)
                table_list = list(table_rows)
                if (not scoped and not table_list and not pairs and not expired()
                        and not (enforce_alignment and verified_pool
                                 and document_context[page["url"]].get("support_level") == "weak_unverified")):
                    fallback_rows = _unconfirmed_scope_fallback_rows(
                        markdown, rows, sorted(hidden_ranges), scope, page, roles
                    )
                    if fallback_rows:
                        scoped = fallback_rows
                        unconfirmed_scope_pages.add(page["url"])
                rows, table_rows = chain(table_list, scoped), ()
            else:
                rows, table_rows = chain(table_rows, scoped), ()
            if (enforce_alignment and verified_pool
                    and document_context[page["url"]].get("support_level") == "weak_unverified"):
                suppressed.add(page["url"])
                rows = (row for row in rows if {"institution", "academic_year"}.issubset(
                    kind for kind, count in Counter(item["kind"] for item in row.scope).items() if count == 1
                ))
        if (enforce_alignment and not (admission_alias or table_ranges or excluded or pairs
                                       or page["url"] in unconfirmed_scope_pages)
                and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
            rows = _passage_rows(markdown, rows, plan, document_context[page["url"]],
                                 max_chars_per_section, clipped_sentences.setdefault(page["url"], {}), expired)
        for row in chain(table_rows, rows):
            if expired():
                break
            if pairs and not matches_pair(row.scope, pairs):
                continue
            if row.heading_path and _HEADING_ONLY.fullmatch(row.index_text):
                continue
            if (row.table_count and not row.code_count and not isinstance(row, _ScopedSection)
                    and document_context[page["url"]].get("weekday_list")):
                row = _schedule_passage(markdown, row, plan, [*selection_ranges(markdown), *table_ranges])
            if (not isinstance(row, _ScopedSection) and not row.code_count and not row.table_count
                    and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
                begin = prose_start(markdown, row.start, row.end, plan)
                if begin == row.end:
                    continue
                if begin > row.start:
                    hidden = sorted([*selection_ranges(markdown), *table_ranges])
                    content = _indexed_text(markdown, begin, row.end, hidden)
                    row = _ProseSection(begin, row.end, row.heading_path, content, 0, 0,
                                        (row.start, row.end))
                elif (row.heading_path and len(row.index_text) == row.end - begin
                      and (lead := heading_lead(markdown, begin, row.end, plan))):
                    if lead.end == begin:
                        continue
                    row = _ProseSection(begin, lead.end, row.heading_path, markdown[begin:lead.end],
                                        0, 0, (begin, row.end), heading_only=True)
            view = PreparedText(row.index_text, markdown=True)
            if (document_context[page["url"]].get("refutation_sense_negation")
                    and not (row.code_count or row.table_count)):
                allowed_spans = _allowed_sense_negation_spans(view, plan)
                if allowed_spans:
                    view = view.relax_sense_negation_spans(allowed_spans)
            if (enforce_alignment and len(row.heading_path) > 1 and not row.code_count
                    and not row.table_count and (alternatives or plan.exclude_terms)):
                parent = heading_starts.get(page["url"], {}).get(row.start, row.start)
                if _opposed_parent(row.heading_path, alternatives, plan, view, markdown[parent:row.start]):
                    continue
            counts = Counter(match.group().casefold() for match in _TOKEN.finditer(positive_index_text(row.index_text, plan, view=view)))
            schedule = document_context[page["url"]].get("weekday_list") and not (row.code_count or row.table_count)
            tokens, weights = _matching_tokens(row.index_text, terms, auxiliary, plan=plan, view=view,
                                                schedule=schedule)
            for unsupported in terms - tokens:
                counts.pop(unsupported, None)
            for additional in tokens - set(counts):
                counts[additional] = 1
            corpus.append((page, row, counts, excluded, weights, view))
    df = Counter(term for _, _, counts, _, _, _ in corpus for term in terms if counts[term])
    average = sum(sum(counts.values()) for _, _, counts, _, _, _ in corpus) / max(1, len(corpus))
    scored = []
    for page, section, counts, excluded, weights, view in corpus:
        if expired():
            break
        score, matched = 0.0, sorted(terms & set(counts))
        is_decision_rescued = document_context[page["url"]].get("reason") == "decision_semantic_alignment"
        if admission_alias and not relevant_terms.intersection(matched) and not is_decision_rescued:
            continue
        length = sum(counts.values())
        headings = _matching_tokens(" ".join(section.heading_path), terms, auxiliary, plan=plan)[0]
        for term in matched:
            frequency = counts[term]
            idf = math.log(1 + (len(corpus) - df[term] + .5) / (df[term] + .5))
            value = idf * frequency * 2.2 / (frequency + 1.2 * (.25 + .75 * length / max(average, 1)))
            score += value * (2 if term in headings else 1) * weights.get(term, 1)
            if term.startswith("--") or "_" in term or "." in term or term in explicit_terms:
                score += 2 * weights.get(term, 1)
        if matched:
            alignment = section_alignment(section.index_text, section.heading_path, plan,
                document_context[page["url"]], token_count=length,
                protected=bool(section.code_count or section.table_count), view=view,
                source_span=(section.start, section.end), table_evidence=getattr(section, "table_evidence", None))
            if enforce_alignment and not alignment["eligible"]:
                continue
            score = (score * alignment["score_multiplier"] + alignment["score_bonus"]
                     + min(3.0, document_context[page["url"]]["score"] * .25))
            if isinstance(section, _ScopedSection):
                score += .5 * len({item["kind"] for item in section.scope}) + section.local_value
            dependent = (isinstance(section, _DependentSection)
                         or isinstance(section, _TableSection) and section.history_term
                         or page["url"] in unconfirmed_scope_pages)
            level = "weak" if dependent else alignment["level"]
            scored.append((score, page, section, matched, excluded, level))
        elif is_decision_rescued and len(section.index_text.strip()) >= 40:
            base_score = 1.0 + min(2.0, document_context[page["url"]]["score"] * .25)
            level = "weak" if page["url"] in unconfirmed_scope_pages else "medium"
            scored.append((base_score, page, section, matched, excluded, level))
    best = max((row[0] for row in scored), default=0)
    ordered = sorted(scored, key=lambda row: -row[0])
    # A passing use of a rare verb can outrank a definition. Only rotate
    # existing weak prose slots on the same page, keeping scores and floors.
    if (enforce_alignment and not (requested_scope or admission_alias)
            and (title := author_query_title(plan)) and _prefer_korean_prose(plan)):
        slots_by_url = {}
        for i, (score, page, section, _, _, level) in enumerate(ordered):
            if (level != "weak" or page.get("title") != title or score < max(.1, best * .25)
                    or section.table_count or section.code_count or isinstance(section, _ScopedSection)):
                continue
            slots = slots_by_url.setdefault(page["url"], [])
            if (slots and section.heading_path and section.heading_path[-1] in {"내용 요약", "요약", "정의"}
                    and section.end - section.start <= max_chars_per_section
                    and author_lead(page["markdown"][section.start:section.end], title)):
                carry = ordered[i]
                for slot in slots:
                    ordered[slot], carry = carry, ordered[slot]
                ordered[i] = carry
                slots.clear()
            else:
                slots.append(i)
    # First give up to two passages per source a chance; fill remaining
    # slots afterwards. All scores use the same cross-document corpus.
    counts, first, overflow = Counter(), [], []
    for item in ordered:
        url = item[1]["url"]
        (first if counts[url] < 2 else overflow).append(item)
        counts[url] += 1
    # Give each requested edition its own slot before consuming more slots
    # on the same edition. Ambiguous labels cannot satisfy a side.
    comparison_kind = next((kind for kind, values in requested_scope.items() if len(values) > 1), None)
    if not comparison_kind and role_hint and len(role_hint[1]) > 1 and any(
            "source_role" in scope for scope in page_scopes.values()):
        comparison_kind = "source_role"
    if comparison_kind:
        sides, remainder = set(), []
        first = []
        for item in ordered:
            side = {value["value"] for value in getattr(item[2], "scope", ()) if value["kind"] == comparison_kind}
            if len(side) == 1 and side.isdisjoint(sides):
                first.append(item)
                sides.update(side)
            else:
                remainder.append(item)
        overflow = remainder
    seen_section_urls = set()
    prefer_prose = (enforce_alignment and not (requested_scope or comparison_kind or admission_alias)
                    and _prefer_korean_prose(plan))
    verified_floor, regular_floor = max(.1, best * .15), max(.1, best * .25)
    prose_floor = regular_floor
    if prefer_prose and ordered and _reference_section(ordered[0][2]):
        # A bibliography can repeat the query in every book title. Compare
        # potential replacements with the best non-reference passage, while
        # retaining the absolute lower bound used for verified passages.
        best_prose = next((row[0] for row in ordered if not _reference_section(row[2])), best)
        prose_floor = max(verified_floor, best_prose * .25)
    reference_slots, displaced_references = {}, []
    recovered, heading_leads, guide_items, raw_markup = [], [], [], {}

    def passages():
        for item in chain(first, overflow):
            yield item, False
        # An item can match only via a compound time label. Reserve all
        # existing slots before checking weaker items in source order.
        room = max_sections - len(sections) - len(displaced_references) - len(recovered) - len(heading_leads)
        if (room <= 0 or not sections or not enforce_alignment or requested_scope or admission_alias
                or not (guide := program_request(plan))):
            return
        guide_pages = {}
        for item in scored:
            if len(guide_items) >= room or expired():
                return
            score, page, section, matched, _, level = item
            url = page["url"]
            if (level != "weak" or score >= regular_floor or guide.activity not in matched
                    or url not in seen_section_urls or _reference_section(section)
                    or type(section) is not Section or section.code_count or section.table_count
                    or section.end - section.start > max_chars_per_section
                    or section.index_text != page["markdown"][section.start:section.end]):
                continue
            if url not in guide_pages:
                guide_pages[url] = has_program_notice(guide, plan, page, document_context[url], sections)
            if guide_pages[url] and program_entry(guide, section):
                yield item, True

    for (score, page, section, matched, excluded, section_level), supplemental in passages():
        if expired():
            break
        heading_only = isinstance(section, _ProseSection) and section.heading_only
        if heading_only and len(sections) + len(recovered) + len(heading_leads) >= max_sections:
            continue
        url = page["url"]
        is_decision_rescued = document_context[url].get("reason") == "decision_semantic_alignment"
        verified = (document_context[url].get("support_level") in {"strong", "moderate"}
                    and section_level in {"strong", "medium"})
        first_for_page = url not in seen_section_urls
        floor = verified_floor if verified and first_for_page else regular_floor
        allow_rescued_floor = is_decision_rescued and first_for_page and score >= .1
        ordinary = len(sections) < max_sections and (score >= floor or allow_rescued_floor or supplemental)
        # A reference can provisionally take the first verified passage's
        # slot. Check later prose from that same page at the same floor.
        # A weaker match can only take an equally weak reference slot
        # within the same article, with its literal subject in the excerpt.
        slots = reference_slots.get(url)
        weak_exchange = (bool(slots) and section_level == "weak" and score >= prose_floor
                         and document_context[url].get("support_level") == "moderate"
                         and plan.clarity == "multi_term"
                         and all(sections[i]["intent_alignment"]["level"] == "weak" for i, _ in slots))
        replace_reference = (slots and (weak_exchange or verified and score >= verified_floor)
                             and not (heading_only or section.code_count or section.table_count)
                             and not _reference_section(section))
        if not ordinary and not replace_reference:
            continue
        excerpt_terms = relevant_terms
        markdown = page["markdown"]
        ranges = selection_ranges(markdown)
        if page["url"] in managed_tables:
            ranges = [*ranges, *managed_tables[page["url"]]]
        scoped_excerpt = isinstance(section, _ScopedSection)
        clipped = clipped_sentences.get(page["url"], {})
        span = (section.start, section.end) if scoped_excerpt else _excerpt(
            markdown, section, excerpt_terms, max_chars_per_section, auxiliary,
            plan=plan, allow_unmatched=is_decision_rescued, excluded_ranges=ranges,
            clipped=clipped, expired=expired if deadline is not None else None,
            schedule=document_context[url].get("weekday_list") in matched)
        if "total_timeout" in warnings:
            break
        archive_offsets = not page.get("quality", {}).get("cache_source_revalidation")
        if span is None:
            if not ordinary:
                continue
            warnings.append("oversized_protected_block")
            if continuation is None and archive_offsets:
                for left, right in _blocks(page["markdown"], section.start, section.end):
                    body = page["markdown"][left:right]
                    if (right - left > max_chars_per_section
                            and (_protected_blocks(body)[0] or "|" in body)
                            and excerpt_terms.intersection(_matching_tokens(body, excerpt_terms, auxiliary, plan=plan)[0])):
                        continuation = {"url": page["url"], "offset": left,
                            "reason": "oversized_protected_block", "limited": True,
                            "reader": "read_archive" if archived else "source_url"}
                        break
            continue
        fallback = isinstance(span, _HeadingFallback)
        if fallback:
            # A clipped window can begin inside an opaque HTML element.
            if markdown not in raw_markup:
                raw_markup[markdown] = "<" in markdown and bool(re.search(r"<[A-Za-z!/?]", markdown))
            if (len(sections) + len(recovered) >= max_sections or raw_markup[markdown]
                    or page.get("content_kind") in {"metadata_observation", "collection_record"}):
                continue
        start, end = span
        text = page["markdown"][start:end]
        if section.heading_path and _HEADING_ONLY.fullmatch(text):
            continue
        _, codes, tables = _protected_blocks(text)
        table_row = isinstance(section, _TableSection)
        use_local_index = table_row or isinstance(section, _DependentSection)
        evidence_text = section.index_text if use_local_index else text
        if table_row:
            tables = 1
        token_count = len(_TOKEN.findall(evidence_text))
        excerpt_alignment = section_alignment(evidence_text, section.heading_path, plan,
            document_context[page["url"]], token_count=token_count,
            protected=bool(codes or tables), source_span=(start, end),
            table_evidence=getattr(section, "table_evidence", None))
        if excerpt_alignment.get("weekday_list") and (
                span in clipped or _incomplete_schedule(markdown, start, end, section)):
            continue
        # Be conservative with labels, isolated terms and disclaimed topics.
        reread = isinstance(span, _ClippedHeadingFallback)
        if reread and (span not in clipped or not excerpt_alignment["eligible"]
                       or excerpt_alignment["weak_short_terms"] or excerpt_alignment["denied_only_terms"]
                       or document_context[page["url"]].get("support_level") not in {"strong", "moderate"}):
            continue
        if fallback:
            # An exclusion may be just beyond the cut. Check the actual
            # sentence before telling the caller to reopen that range.
            source = markdown[slice(*clipped[span])] if reread else text
            if ((not reread and excerpt_alignment["level"] != "strong") or codes or tables
                    or token_count <= len(excerpt_terms)
                    or (len(excerpt_terms) > 1 and excerpt_alignment["score_bonus"] <= 0)
                    or not _independent_prose(source, plan)):
                continue
            if expired():
                break
        if is_decision_rescued:
            if enforce_alignment and not excerpt_alignment["eligible"] and (
                excerpt_alignment["matched_terms"] or excerpt_alignment["denied_only_terms"]
            ):
                continue
        else:
            if enforce_alignment and not excerpt_alignment["eligible"]:
                continue
            if admission_alias and not relevant_terms.intersection(_matching_tokens(evidence_text, relevant_terms, auxiliary, plan=plan)[0]):
                continue
            checked_text = evidence_text if use_local_index else _indexed_text(markdown, start, end, ranges)
            if not terms.intersection(_matching_tokens(checked_text,
                                                       terms, auxiliary, plan=plan)[0]):
                continue
        scope_start, scope_end = getattr(section, "parent_range", (section.start, section.end))
        if (text.startswith("**") and not (scoped_excerpt or codes or tables or fallback or span in clipped
                                           or replace_reference or is_decision_rescued)
                and excerpt_alignment["eligible"] and end < section.end and len(text) < max_chars_per_section):
            room = max_chars_per_section - len(text)
            lead = _record_description(text, markdown[end:min(section.end, end + room + 32)], room, plan)
            if (lead and not any(a < end + len(lead) and b > end for a, b in ranges)
                    and section_alignment(text + lead, section.heading_path, plan, document_context[page["url"]],
                                          token_count=len(_TOKEN.findall(text + lead))) == excerpt_alignment):
                end += len(lead)
                text = evidence_text = markdown[start:end]
        parent = heading_starts.get(page["url"], {}).get(start)
        if (parent is not None and start == scope_start and end - parent <= max_chars_per_section
                and not (table_row or codes or tables or fallback or span in clipped)
                and not any(a < start and b > parent for a, b in ranges)
                and _prefix_fits(markdown[parent:start], section, page_scopes[page["url"]])):
            start = scope_start = parent
            text = evidence_text = markdown[start:end]
        meta = copy.deepcopy(page["devdocs"])
        anchors = meta.pop("anchors", {})
        meta.pop("attempted_urls", None)
        anchor = anchors.get(section.heading_path[-1]) if section.heading_path else None
        if (admission_alias and "모집안내" in _ranking_tokens(text, preserve={"모집안내"})
                and "모집요강" not in _ranking_tokens(text, preserve={"모집요강"})):
            kinds = ["admissions_guide_alias"]
        else:
            kinds = ["query_terms"] if terms.intersection(_ranking_tokens(evidence_text, preserve=terms)) else []
        kinds.extend(sorted({match.term.kind for match in auxiliary_matches(evidence_text, auxiliary)
                             if terms.intersection(match.term.parts)}))
        local_index = section.index_text if scoped_excerpt else _indexed_text(markdown, start, end, ranges)
        local_terms = terms.intersection(_matching_tokens(local_index, terms, auxiliary, plan=plan)[0])
        if table_row and section.history_term:
            kinds.append("korean_ordinal_history")
            local_terms.add(section.history_term)
        if (isinstance(section, _DependentSection) or (table_row and section.history_term)
                or url in unconfirmed_scope_pages):
            excerpt_alignment["level"] = "weak"
        if day := excerpt_alignment.get("weekday_list"):
            kinds.append("korean_weekday_list")
            local_terms.add(day)
        local_terms = sorted(local_terms)
        if replace_reference:
            replace_reference = (not (fallback or codes or tables or span in clipped)
                                 and (excerpt_alignment["level"] in {"strong", "medium"} or (
                                     weak_exchange and not excerpt_alignment["weak_short_terms"]
                                     and not excerpt_alignment["denied_only_terms"]))
                                 and _supported_prose(local_index, str(page.get("title") or ""),
                                                      plan, local_terms, require_subject=weak_exchange))
            if not ordinary and not replace_reference:
                continue
        evidence = section.scope if scoped_excerpt else ()
        scope_counts = Counter(item["kind"] for item in evidence)
        references = inline_api_evidence(
            text, page.get("final_url") or page["url"],
            document_context[page["url"]].get("inline_api_references", {}).keys(),
        )
        scope = page_scopes[page["url"]]
        scope_data = {"scope_evidence": list(evidence),
                      "unconfirmed_scope": sorted(kind for kind in scope if scope_counts[kind] != 1)
                      } if scope or evidence else {}
        target = heading_leads if heading_only else recovered if fallback else sections
        if supplemental:
            target = guide_items
        target.append({"url": page["url"], "text": text, "heading_path": list(section.heading_path),
            "char_range": [start, end], "section_char_range": [scope_start, scope_end],
            "score": round(score, 4), "matched_terms": local_terms, "excluded_regions": excluded,
            "intent_alignment": {"level": ("medium" if is_decision_rescued and not excerpt_alignment["matched_terms"]
                                           and url not in unconfirmed_scope_pages
                                           else excerpt_alignment["level"]),
                                 "document_level": document_context[page["url"]]["level"]},
            "code_count": codes,
            "table_count": tables,
            "truncated": start != scope_start or end != scope_end,
            "continue": {"url": page["url"], "offset": end} if archive_offsets and end < scope_end else None,
            "academic_years": sorted(set(_ACADEMIC_YEAR_RE.findall(text))),
            "match_kinds": kinds,
            "table_structure": ("source_cell" if "cell_text_sha256" in section.table_evidence else "source_row")
                if table_row else (
                "not_reconstructed" if is_pdf_extraction(page) else "source_extraction"),
            "anchor": {"verified": bool(anchor), "id": anchor}, **meta, **scope_data,
            **({"inline_api_references": references} if references else {}),
            **({"table_evidence": section.table_evidence} if table_row else {}),
            **({"quote_eligible": False, "quote_omission_reason": "incomplete_sentence",
                "sentence_char_range": list(clipped[span])} if not table_row and span in clipped else {})})
        if supplemental:
            target[-1]["intent_alignment"]["level"] = "weak"
        elif heading_only:
            if span not in clipped:
                target[-1].update(quote_eligible=False, quote_omission_reason="heading_only_match")
            target[-1]["intent_alignment"]["level"] = "weak"
        elif not fallback:
            if replace_reference:
                # Rotate only this page's reference positions. Keep the
                # score order of its references and every other page's slot.
                slots = reference_slots.pop(url)
                for position, _ in slots:
                    sections[position], sections[-1] = sections[-1], sections[position]
                if weak_exchange:
                    # References moved one position down, possibly into
                    # the new last slot. Keep their original scores.
                    positions = [pos for pos, _ in slots[1:]]
                    if ordinary:
                        positions.append(len(sections) - 1)
                    if positions:
                        reference_slots[url] = [(pos, prev) for pos, (_, prev) in zip(positions, slots)]
                if not ordinary:
                    # Do not spend another source's first-pass slot on the
                    # displaced entry, even if the budget is not full yet.
                    displaced = sections.pop()
                    if slots[-1][1] >= regular_floor:
                        displaced_references.append((slots[-1][1], displaced))
            elif (prefer_prose and (first_for_page or url in reference_slots)
                  and not (scope or is_decision_rescued or section.code_count or section.table_count)
                  and page.get("content_kind") not in {"metadata_observation", "collection_record"}
                  and _reference_section(section)):
                reference_slots.setdefault(url, []).append((len(sections) - 1, score))
            seen_section_urls.add(url)
    # Recovered passages must not change the priority of successful ones.
    displaced_references.sort(key=lambda pair: -pair[0])
    sections.extend(row for _, row in displaced_references[:max_sections - len(sections)])
    sections.extend(recovered[:max_sections - len(sections)])
    sections.extend(heading_leads[:max_sections - len(sections)])
    sections.extend(guide_items[:max_sections - len(sections)])
    selected_urls = {section["url"] for section in sections}
    omitted = [{"url": page["url"], "reason": (
        "suppressed_by_verified_pool" if page["url"] in suppressed else
        "selection_timeout" if "total_timeout" in warnings else "no_selected_section"),
        "alignment_reason": document_context[page["url"]]["reason"],
        "support_level": document_context[page["url"]]["support_level"]}
        for page in loaded if page["url"] not in selected_urls]
    return {"sections": sections, "continue": continuation, "warnings": warnings,
            "alignments": alignments, "rejected_pages": rejected, "omitted_pages": omitted}
