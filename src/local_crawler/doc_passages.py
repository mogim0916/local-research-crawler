"""Exact passages of a section: windows, excerpts and the prose that can stand alone."""

from __future__ import annotations

from itertools import chain
import re
from typing import NamedTuple
import unicodedata
from urllib.parse import urlsplit

from ._korean_passages import korean_passage
from ._prose_evidence import prose_start
from ._section_notes import pipe_atoms
from ._section_scope import mask_examples
from .doc_scopes import (
    _ATX_LABEL, _LOCAL_TITLE, _PROSE_SCOPE_START, _SCOPE_NOISE, _SENTENCE_END, _heading_scopes, _local_partitions,
)
from .doc_sections import (
    Section, _DependentSection, _FENCE, _HEADING_ONLY, _HTML_TABLE_START_RE, _ProseSection, _ScopedSection, _blocks,
    _excluded_ranges, _protected_blocks, _sha, _term_position,
)
from .doc_terms import _HANGUL_TERM_RE, _TOKEN, _matching_tokens
from .korean_match import auxiliary_terms
from .query_intent import (
    PreparedText, _QUOTED_PROSE, _SOURCE_PARTICLES, _UNCONFIRMED_LABEL, _VERSION_PATH, _bounded_label,
    _comparison_query, _exclusions, _must_match_term, _near, _required_evidence, _visible_markdown,
    matched_query_terms, positive_index_text, section_alignment, weekday_schedule_term,
)
from .query_language import literal_variants

_TRACK_TIME = re.compile(r"(?m)^\d{1,2}:\d{2}\s+\w")
_LINK_DESTINATION = re.compile(r"(?<=\])\([^\n)]*\)")


def _window_atoms(text, left, right, maximum):
    for start, end in pipe_atoms(text, _blocks(text, left, right), right):
        if end - start <= maximum:
            yield start, end
            continue
        body = text[start:end]
        if _protected_blocks(body)[0] or "|" in body:
            yield start, end
            continue
        # A heading need not have an intervening blank line. Treat it as a
        # separate atom, so a complete following sentence can still fit.
        heading = _HEADING_ONLY.match(body) if "\n" in body else None
        if heading and heading.end() < len(body):
            yield start, start + heading.end()
            start += heading.end()
            body = text[start:end]
        cursor = start
        for marker in _SENTENCE_END.finditer(body):
            boundary = start + marker.end()
            yield cursor, boundary
            cursor = boundary
        yield cursor, end


def _inside_value(text, at):
    """Avoid cutting a signed decimal, a combining mark, or a decomposed Hangul syllable."""
    if not 0 < at < len(text):
        return False
    prev, char = text[at - 1], text[at]
    if unicodedata.combining(char) or "\u1161" <= char <= "\u1175" or "\u11a8" <= char <= "\u11c2":
        return True
    if char.isdecimal():
        return prev.isdecimal() or prev in "−+-,."
    return prev.isdecimal() and (char in "%‰" or (
        char in ",." and at + 1 < len(text) and text[at + 1].isdecimal()))


def _word_start(text, left, match):
    """Avoid opening on a fraction of a value, without losing the match."""
    if left and not text[left - 1].isspace():
        gap = re.search(r"\s+", text[left:match])
        if gap:
            return left + gap.end()
        while left < match and _inside_value(text, left):
            left += 1
    return left


def _match_window(body, found, maximum):
    left = _word_start(body, max(0, found - maximum // 4), found)
    right = min(left + maximum, len(body))
    # If a later value would be split, leave the whole word to the next read.
    if right < len(body) and not body[right].isspace() and not body[right - 1].isspace():
        right = next((i for i in range(right - 1, max(found, right - maximum // 4), -1)
                      if body[i].isspace()), right)
        boundary = right
        while boundary > found and _inside_value(body, boundary):
            boundary -= 1
        if boundary > found:
            right = boundary
    return left, right


def _sentence_windows(body, maximum, terms, auxiliary, plan, expired):
    """Try the conclusion first, then the early match if the tail lost terms."""
    found = _term_position(body, terms, auxiliary, plan=plan)
    if found is None or expired and expired():
        return
    tail = len(body) - maximum
    # An early mention need not be the only one. Keep the usual term ranking
    # if the ending has fewer matches. Never stitch two fragments together.
    later = found - tail if found >= tail else _term_position(body[tail:], terms, auxiliary, plan=plan)
    if later is not None:
        left = _word_start(body, tail, tail + later)
        if not _inside_value(body, left):
            yield left, len(body)
            if found >= tail:
                return
    yield _match_window(body, found, maximum)


def _leading_paragraph_span(text, start, end, maximum, clipped, *, focus=None):
    """Fallback for semantic matches, subject to the same boundaries as lexical hits."""
    atoms = _window_atoms(text, start, end, maximum)
    for left, right in atoms:
        if focus is not None and right <= focus:
            continue
        if right - left > maximum:
            body = text[left:right]
            if "|" in body or _protected_blocks(body)[0] or _HEADING_ONLY.fullmatch(body):
                return None
            body = body.rstrip()
            if len(body) <= maximum:
                return (left, left + len(body)) if body else None
            a, b = _match_window(body, focus - left if focus is not None else 0, maximum)
            span = left + a, left + b
            if clipped is not None:
                clipped[span] = (left, left + len(body))
            return span
        for _, next_end in atoms:
            if next_end - left > maximum:
                break
            right = next_end
        return left, right
    return None


def _source_windows(text, left, right, maximum, terms, auxiliary, plan, references=(), *,
                    clipped=None, expired=None):
    """Enumerate adjacent windows over paragraph/sentence boundaries."""
    atoms = list(_window_atoms(text, left, right, maximum))
    last = 0
    for index, (start, end) in enumerate(atoms):
        if end - start > maximum:
            if expired and expired():
                return
            body = text[start:end]
            if _protected_blocks(body)[0] or "|" in body:
                continue
            # Whitespace after a sentence is expendable. Its last word is not.
            start += len(body) - len(body.lstrip())
            body = body.strip()
            end = start + len(body)
            if len(body) <= maximum:
                if body:
                    yield start, end
                continue
            # Prefer an entire authored reference to the incidental version
            # strings in the Markdown destinations of neighboring links.
            if references and "[`" in body:
                folded = body.casefold()
                found = next((position for term in references
                              if (position := folded.find("[`" + term.casefold() + "`]")) >= 0), None)
                if found is not None:
                    window_start = start + max(0, found - maximum // 4)
                    yield window_start, min(end, window_start + maximum)
                    tail = len(body) - maximum
                    destination = next((mark for mark in _LINK_DESTINATION.finditer(body)
                                        if mark.start() <= tail < mark.end()), None)
                    yield start + (destination.end() if destination else tail), end
                    continue
            for a, b in _sentence_windows(body, maximum, terms, auxiliary, plan, expired):
                span = (start + a, start + b)
                if clipped is not None:
                    clipped[span] = (start, end)
                yield span
            continue
        last = max(last, index)
        while last + 1 < len(atoms) and atoms[last + 1][1] - start <= maximum:
            last += 1
        yield start, atoms[last][1]


def _scope_windows(markdown, rows, ranges, requested, page, plan, terms, auxiliary, maximum, expired, references,
                   roles=None, *, clipped=None):
    ranges = sorted(ranges)
    version = _VERSION_PATH.search(urlsplit(page.get("final_url") or page["url"]).path)
    url_scope = {}
    if version and "version" in requested:
        value = version[1]
        if value not in requested["version"]:
            return
        url_scope = {"version": {value: {"kind": "version", "value": value,
            "source": "captured_url", "url": page.get("final_url") or page["url"]}}}
    for original, headings in zip(rows, _heading_scopes(markdown, rows, requested, ranges, roles), strict=True):
        if expired():
            break
        for left, right, scope in _local_partitions(markdown, original, {**url_scope, **headings}, requested, ranges):
            if expired():
                return
            if any(kind in scope and not values.intersection(scope[kind]) for kind, values in requested.items()):
                continue
            if "title" in requested and "title" not in scope:
                continue
            evidence = tuple(item for kind in requested for item in scope.get(kind, {}).values())
            known_terms = {value for values in requested.values() for value in values}
            candidates = {}
            begin = left
            if (not original.code_count and not original.table_count
                    and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
                begin = prose_start(markdown, left, right, plan)
            for start, end in _source_windows(markdown, begin, right, maximum, terms, auxiliary, plan, references,
                                              clipped=clipped, expired=expired):
                if expired():
                    return
                if any(a < end and b > start for a, b in ranges):
                    continue
                text = markdown[start:end]
                # Compare a local body with a local body. Standalone labels
                # and navigation should contribute scope without winning on text.
                heading = _ATX_LABEL.match(text)
                if (heading and not text.partition("\n")[2].strip()
                        or _LOCAL_TITLE.fullmatch(text.strip())
                        or _SCOPE_NOISE.match(text.lstrip()) and "\n" not in text.strip()):
                    continue
                visible_labels = _LINK_DESTINATION.sub("", text)
                match = set(matched_query_terms(visible_labels, plan, terms))
                if not match:
                    continue
                topic = match - known_terms
                link_support = sum(href in text for href in references.values())
                track_support = len(_TRACK_TIME.findall(text)) if "record_format" in requested else 0
                # Preserve source order between sentences. Within one oversized
                # sentence an equally relevant ending is offered first.
                origin = clipped.get((start, end), (start, end))[0] if clipped else start
                rank = (link_support, -start if link_support else 0, track_support,
                        sum(min(len(term), 16) for term in topic), len(topic),
                        len(match), -origin)
                candidates[(start, end)] = rank
            if not candidates:
                continue
            (start, end), (link_support, _, track_support, *_) = max(candidates.items(), key=lambda candidate: candidate[1])
            text = markdown[start:end]
            _, codes, tables = _protected_blocks(text)
            yield _ScopedSection(start, end, original.heading_path, _LINK_DESTINATION.sub("", text),
                                 codes, tables, evidence, (left, right),
                                 4 * link_support + .5 * min(track_support, 8))


_SCRIPT_RE = (
    ("hangul", re.compile(r"[\uac00-\ud7a3]")),
    ("latin", re.compile(r"[A-Za-z]")),
    ("kana_han", re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")),
)
_NUMERIC_SCOPE_KINDS = frozenset({"academic_year", "edition_year", "version"})


def _text_scripts(values) -> set[str]:
    joined = " ".join(values)
    return {name for name, pattern in _SCRIPT_RE if pattern.search(joined)}


def _cross_lingual_scope_gap(kind: str, requested_values, observed_values) -> bool:
    if kind in _NUMERIC_SCOPE_KINDS:
        return False
    req_scripts = _text_scripts(requested_values)
    obs_scripts = _text_scripts(observed_values)
    return bool(req_scripts and obs_scripts and req_scripts.isdisjoint(obs_scripts))


def _unconfirmed_scope_fallback_rows(markdown, rows, ranges, requested, page, roles=None):
    """Yield clean, unconfirmed-scope candidate rows for a decision-rescued document.

    Only permits partitions whose observed scope labels are absent or belong to a
    disjoint alphabetic script (e.g., Korean query vs English document), never
    same-script, numeric/version, or explicit work-title mismatches.
    """
    version = _VERSION_PATH.search(urlsplit(page.get("final_url") or page["url"]).path)
    url_scope = {}
    if version and "version" in requested:
        value = version[1]
        if value not in requested["version"]:
            return []
        url_scope = {"version": {value: {"kind": "version", "value": value,
            "source": "captured_url", "url": page.get("final_url") or page["url"]}}}
    if "title" in requested:
        return []
    fallback = []
    for original, headings in zip(rows, _heading_scopes(markdown, rows, requested, ranges, roles), strict=True):
        for left, right, scope in _local_partitions(markdown, original, {**url_scope, **headings}, requested, ranges):
            if any(
                kind in scope
                and not values.intersection(scope[kind])
                and not _cross_lingual_scope_gap(kind, values, scope[kind])
                for kind, values in requested.items()
            ):
                continue
            exclusions = [(max(left, a), min(right, b)) for a, b in ranges if a < right and b > left]
            if exclusions:
                protected, _, _ = _protected_blocks(markdown[left:right])
                for p_left, p_right, _ in protected:
                    p_left, p_right = left + p_left, left + p_right
                    exclusions = [(min(a, p_left), max(b, p_right)) if a < p_right and b > p_left else (a, b)
                                  for a, b in exclusions]
                exclusions.sort()
                clean, cursor = [], left
                for a, b in exclusions:
                    if a > cursor:
                        clean.append((cursor, a))
                    cursor = max(cursor, b)
                if cursor < right:
                    clean.append((cursor, right))
            else:
                clean = [(left, right)]
            for start, end in clean:
                body = markdown[start:end]
                if not body.strip() or (original.heading_path and _HEADING_ONLY.fullmatch(body)):
                    continue
                if exclusions:
                    trimmed_start = start + len(body) - len(body.lstrip("\r\n"))
                    trimmed_end = start + len(body.rstrip("\r\n"))
                    if trimmed_start < trimmed_end:
                        start, end = trimmed_start, trimmed_end
                        body = markdown[start:end]
                    if not body.strip() or (original.heading_path and _HEADING_ONLY.fullmatch(body)):
                        continue
                _, codes, tables = _protected_blocks(body)
                fallback.append(Section(start, end, original.heading_path, body, codes, tables))
    return fallback


class _HeadingFallback(NamedTuple):
    """A source span that can fill a free slot after normal selection."""
    start: int
    end: int


class _ClippedHeadingFallback(_HeadingFallback):
    """An incomplete tie can offer a reread, never an independent quotation."""

    __slots__ = ()


_DISCLAIMED_TOPIC = re.compile(
    r"(?:관한|대한|다룬|다루는|소개하는|설명하는|관련(?:된|한)?)\s*(?:보도\s*)?"
    r"(?:글|자료|문서|안내문?|주제|내용|페이지|소식|기사|보고서|공지|게시물)[이가은는도]?\s*아(?:니|닌|닙|님)"
)
_LINK_PROMPT = re.compile(
    r"^(?:please\s+)?(?:(?:click|tap)\s+here|(?:follow|visit)\s+(?:this|the)\s+link)\b|"
    r"(?:바로\s*가기|(?:더|자세히)\s*보기|(?:여기|링크)(?:을|를)?\s*클릭(?:하세요|해\s*주세요)?)$",
    re.I,
)


def _independent_prose(text, plan):
    """Require positive body evidence before promoting an otherwise lost span."""
    if plan.exclude_terms:
        if _exclusions(text, plan)[0]:
            return False
    normalized = unicodedata.normalize("NFC", text)
    if _DISCLAIMED_TOPIC.search(normalized):
        return False
    # A series of prompts can repeat every query word without making a claim.
    sentences = (s.strip() for s in re.split(r"[.!?。\n]+", normalized))
    return any(s and not _LINK_PROMPT.search(s) for s in sentences)


_REFERENCE_REQUEST = re.compile(
    r"문헌|참고\s*(?:자료|도서|서적)|서지|주석|각주|미주|인용|출처|저작권|"
    r"\b(?:references?|bibliography|footnotes?|endnotes?|citations?|cite|copyright)\b", re.I,
)
_REFERENCE_LABEL = re.compile(
    r"(?:(?:참고|인용)(?:문헌|자료|도서|서적)|문헌목록|출처|(?:저작권|인용)(?:안내|정보|방법)?|"
    r"references|bibliography|workscited|howtocite|copyright)", re.I,
)
_NOTE_LABEL = re.compile(r"(?:주석|각주|미주|footnotes?|endnotes?)\d*", re.I)
_CITATION_NOTICE = re.compile(r"저작권|인용|출처\s*표(?:시|기)|copyright|[©ⓒ]", re.I)
_QUOTED_WORK = re.compile(r"「[^「」\n]*」|『[^『』\n]*』|《[^《》\n]*》|〈[^〈〉\n]*〉")
# Hold a denial of the subject or availability of its information. A
# negative statement about a separate property can still answer the query.
_UNAVAILABLE_SUBJECT = re.compile(
    rf"{_SOURCE_PARTICLES}\s*(?:(?:관련\s*)?(?:정보|자료|설명|안내|내용){_SOURCE_PARTICLES}\s*)?"
    rf"(?:{_UNCONFIRMED_LABEL.pattern})"
)


def _prefer_korean_prose(plan):
    query = unicodedata.normalize("NFC", plan.raw_query)
    if not _HANGUL_TERM_RE.search(query) or plan.navigation_requested or _comparison_query(plan):
        return False
    return not any(_REFERENCE_REQUEST.search(unicodedata.normalize("NFC", part))
                   for part in (query, plan._context_text, *plan.must_include))


def _reference_section(section):
    # A substantive footnote can itself answer the question.
    for heading in section.heading_path:
        label = "".join(unicodedata.normalize("NFC", heading).split())
        if _REFERENCE_LABEL.fullmatch(label):
            return True
        if _NOTE_LABEL.fullmatch(label) and _CITATION_NOTICE.search(
                unicodedata.normalize("NFC", section.index_text)):
            return True
    return False


def _supported_prose(text, title, plan, matched, *, require_subject=False):
    # Check the actual excerpt outside labels, examples and quoted works.
    visible, headings = _visible_markdown(text, scope_only=True)
    prose = "\n".join(line for i, line in enumerate(visible.split("\n")) if i not in headings)
    prose = _QUOTED_WORK.sub("\x00", _QUOTED_PROSE.sub("\x00", prose))
    view = PreparedText(prose)
    direct = matched_query_terms(prose, plan, matched, view=view)
    if not direct or len(_TOKEN.findall(prose)) <= len(direct) or not _independent_prose(prose, plan):
        return False
    if plan.must_include:
        if not all(_required_evidence(view, _must_match_term(term), plan) for term in plan.must_include):
            return False
    if require_subject or len(direct) == 1:

        subject = unicodedata.normalize("NFC", title).strip()
        if (re.fullmatch("[가-힣]{3,60}", subject)
                and any(subject in literal_variants(term) for term in direct)):
            # A link or label cannot borrow prose from a different sentence.
            name = _bounded_label(subject)
            return any((hit := name.search(sentence)) and not _UNAVAILABLE_SUBJECT.match(sentence, hit.end())
                       and len(_TOKEN.findall(sentence)) > 1 and _independent_prose(sentence, plan)
                       for paragraph in view.prose_positive.split("\n\n")
                       for sentence in _SENTENCE_END.split(paragraph))
        if require_subject:
            return False
    # A lone match on a publisher or generic field should not displace
    # references when the document title identifies a different subject.
    title_terms = matched_query_terms(title, plan)
    return len(direct) > 1 or not title_terms or direct[0] in title_terms


def _record_description(record, tail, room, plan):
    """Keep a contiguous lead when a field list crowds out its own description."""
    title, sep, fields = record.partition("\n\n")
    if not sep or not record.endswith("\n\n") or not (match := _LOCAL_TITLE.fullmatch(title)):
        return ""
    name = match["bold"]
    if not name or not re.fullmatch(r"[가-힣]+(?: [가-힣]+)+", name):
        return ""
    rows = fields.rstrip().splitlines()
    if len(rows) < 2 or not all(re.fullmatch(r"- \*\*[^*]+\*\* .+", row) for row in rows):
        return ""
    if len(matched_query_terms(name, plan)) < 2 or not matched_query_terms(
            " ".join(row.split("**")[1] for row in rows), plan):
        return ""
    names = [name]
    first, *_, last = name.split()
    for row in rows:
        # A catalog designation may precede the alternate name and date.
        if alias := re.match(r"- \*\*(?:다른\s*명칭|별칭|이명)\*\* ([가-힣 ]+)(?=[(,]|$)", row):
            value = alias[1].strip()
            if variant := re.search(rf"\b{first} (?:.{{1,100}} )?{last}$", value):
                names.append(variant[0])
    tail = tail.partition("\n")[0]
    end = 0
    for stop in _SENTENCE_END.finditer(tail):
        sentence = tail[end:stop.end()].rstrip()
        if stop.end() > room or re.search(r"[*#|<>\x60~\[\]]", sentence) or not sentence.endswith("다."):
            break
        if not end and not any(
                sentence.startswith((n + "은 ", n + "는 ")) or sentence.endswith(" " + n + "이다.")
                for n in names):
            return ""
        # Stop on a topic switch instead of carrying another object's facts.
        if end and (_PROSE_SCOPE_START.match(sentence).end()
                    or re.match(r"(?:다른|또 다른|별개|그와 달리) ", sentence)
                    or re.match(r"(?!(?:이|그|해당) )(?:[가-힣]+ ){0,3}[가-힣]+[은는이가] ", sentence)):
            break
        end = stop.end()
    if re.match(r"(?:단|다만|그러나|하지만|예외|반면|그렇지만)(?:[ ,]|$)", tail[end:]):
        return ""
    return tail[:end]


def _expanded_excerpt(span, blocks, maximum):
    # Keep sentence windows and clean partitions at their original bounds.
    if span not in blocks:
        return span
    start, end = span
    for left, right in reversed(blocks):
        if right == start and end - left <= maximum:
            start = left
    for left, right in blocks:
        if left == end and right - start <= maximum:
            end = right
    return start, end


_SCHEDULE_NOTE = re.compile(
    r"[※†‡]|(?<!\w)(?:단[ ,，]|다만|예외)|예약자?만|예약 *필수|(?:입장|접수) *마감"
)


def _incomplete_schedule(markdown, start, end, section):
    # A sentence window may end just before a condition in its paragraph.
    # A table can also separate the hours from a qualifying note.
    left, right = getattr(section, "parent_range", (section.start, section.end))
    if ((start > section.start and markdown[start - 1] != "\n")
            or (end < section.end and markdown[end - 1] != "\n")):
        return True
    return any(_SCHEDULE_NOTE.search(unicodedata.normalize("NFC", fragment))
               for fragment in (markdown[left:start], markdown[end:right]) if fragment)


def _schedule_passage(markdown, row, plan, excluded):
    """Quote one complete stretch of prose, never join material across a table."""
    blocks = pipe_atoms(markdown, _blocks(markdown, row.start, row.end), row.end)
    cursor = row.start
    for left, right in chain(blocks, [(row.end, row.end)]):
        if left < row.end and not _protected_blocks(markdown[left:right])[2]:
            continue
        if left > cursor and not any(a < left and b > cursor for a, b in excluded):
            text = markdown[cursor:left]
            view = PreparedText(text, markdown=True)
            if weekday_schedule_term(view, plan, matched_query_terms(text, plan, view=view)):
                return _ProseSection(cursor, left, row.heading_path, text, 0, 0, (row.start, row.end))
        cursor = right
    return row


def _passage_rows(markdown, rows, plan, document, maximum, clipped, expired):
    """Narrow only an independently eligible source statement.

    Keep the original heading and partition boundaries. Ranking on this
    passage prevents a competing time or credit in another section from
    winning the same source's slot on literal frequency alone.
    """
    if not (focus := korean_passage(plan, markdown, document, maximum=maximum, expired=expired)):
        return rows
    rows = list(rows)
    start, end = focus.start, focus.end
    for row in rows:
        left, right = getattr(row, "parent_range", (row.start, row.end))
        if not left <= start < end <= right or row.code_count or row.table_count:
            continue
        if start < prose_start(markdown, left, right, plan):
            break
        if end - start > maximum:
            span = _leading_paragraph_span(markdown, start, end, maximum, None)
            if not span:
                break
            start, end = span
        text = markdown[start:end]
        record_limit = focus.local_match == "record_limit"
        # For a named absence statement the denial can cover the title too.
        # Rank on the explicit title span and return the full, weak notice.
        index = markdown[slice(*focus.title)] if record_limit else text
        local = section_alignment(index, row.heading_path, plan, document)
        if not matched_query_terms(index, plan) or not local["eligible"]:
            break
        if focus.ranked and not focus.scoped and local["level"] == "weak" and document.get("level") == "strong":
            # A shorter sentence can lose context that made a complete
            # reading possible. Retain the ordinary window if it already
            # covers the requested statement, without upgrading the snippet.
            previous = (row.start, row.end) if isinstance(row, _ScopedSection) else _excerpt(
                markdown, row, set(plan.core_terms), maximum, auxiliary_terms(plan.raw_query),
                plan=plan, excluded_ranges=(), expired=expired)
            if previous and previous[0] <= focus.start and focus.end <= previous[1]:
                break
        evidence = getattr(row, "scope", ())
        if focus.title:
            a, b = focus.title
            if not (left <= a < b <= start or record_limit and start <= a < b <= end):
                break
            title = markdown[a:b]
            evidence += ({"kind": "title", "source": "prose_scope", "value": title,
                          "char_range": [a, b], "text_sha256": _sha(title)},)
        incomplete = (start, end) != (focus.start, focus.end)
        if incomplete:
            # A following qualification did not fit. Keep a reopening hint
            # for the whole statement and never offer the prefix as a quote.
            clipped[start, end] = (focus.start, focus.end)
        kind = _DependentSection if focus.implicit_subject or incomplete else _ScopedSection
        # A locally matched condition can supply a weak lead despite few
        # literal terms. Keep the existing threshold for competing pages.
        local_value = .1 if focus.local_match and document.get("reason") == "partial_meaning_support" else 0
        return [kind(start, end, row.heading_path, index, 0, 0, evidence, (left, right), local_value)]
    return rows


def _excerpt(text: str, section: Section, terms: set[str], maximum: int, auxiliary=(), *, plan=None,
             allow_unmatched: bool = False, excluded_ranges=None, clipped=None, expired=None, schedule=False):
    all_excluded = excluded_ranges if excluded_ranges is not None else _excluded_ranges(text)
    exclusions = [(max(section.start, a), min(section.end, b))
                  for a, b in all_excluded if a < section.end and b > section.start]
    if not exclusions and section.end - section.start <= maximum:
        return section.start, section.end

    def choose(spans, blocks=()):
        winner, score, winner_terms, held = None, 0, set(), None
        for span in spans:
            if expired and expired():
                return None
            if not span:
                continue
            if isinstance(span, _ClippedHeadingFallback):
                held = held or span
                continue
            if isinstance(span, _HeadingFallback):
                return span
            body = text[slice(*span)]
            # A complete match normally ends the search. Only an unmergeable
            # heading needs another, independently supported prose candidate.
            fallback = winner is not None and score == len(terms)
            if fallback:
                if (_FENCE.match(body) or "|" in body or _SCOPE_NOISE.match(body.lstrip())
                        or _HEADING_ONLY.fullmatch(body) or _LOCAL_TITLE.fullmatch(body.strip())):
                    continue
                body = mask_examples(body)
            tokens, weights = _matching_tokens(body, terms, auxiliary, plan=plan, schedule=schedule)
            matches = terms.intersection(tokens)
            hits = len(matches)
            # A clipped sentence may repeat the heading with extra Korean
            # aliases (e.g. an identifier with a particle). These weaker hits
            # must not bypass the safeguards for a tied rereading lead.
            reread = (not fallback and score >= 2 and matches >= winner_terms
                      and plan is not None and clipped and span in clipped and section.heading_path
                      and _HEADING_ONLY.fullmatch(text, *winner)
                      and all(term in weights and re.search("[가-힣]", term)
                              for term in matches - winner_terms))
            if reread:
                if held:
                    continue
                body = mask_examples(body)
                if _SCOPE_NOISE.match(body.lstrip()) or not _near(
                        positive_index_text(body, plan), winner_terms, plan, normalized=True):
                    continue
            if reread or (fallback and hits == score):
                if plan and plan.must_include:
                    view = PreparedText(body, markdown=True).literal_view
                    if not all(_required_evidence(view, _must_match_term(t), plan) for t in plan.must_include):
                        continue
                if fallback:
                    return _HeadingFallback(*_expanded_excerpt(span, blocks, maximum))
                held = _ClippedHeadingFallback(*span)
                continue
            if hits > score:
                winner, score, winner_terms, held = span, hits, matches, None
                if score == len(terms):
                    winner = _expanded_excerpt(winner, blocks, maximum)
                    if not section.heading_path or not _HEADING_ONLY.fullmatch(text, *winner):
                        return winner
        if winner and score < len(terms):
            winner = _expanded_excerpt(winner, blocks, maximum)
            if held and _HEADING_ONLY.fullmatch(text, *winner):
                return held
        return winner or held

    if exclusions:
        protected, _, _ = _protected_blocks(text[section.start:section.end])
        for left, right, _ in protected:
            left, right = section.start + left, section.start + right
            exclusions = [(min(a, left), max(b, right)) if a < right and b > left else (a, b)
                          for a, b in exclusions]
        exclusions.sort()
        clean, cursor = [], section.start
        for left, right in exclusions:
            if left > cursor:
                clean.append((cursor, left))
            cursor = max(cursor, right)
        if cursor < section.end:
            clean.append((cursor, section.end))
        spans = []
        for left, right in clean:
            if expired and expired():
                return None
            subset = Section(left, right, section.heading_path, text[left:right], 0, 0)
            span = _excerpt(text, subset, terms, maximum, auxiliary, plan=plan,
                            allow_unmatched=allow_unmatched, excluded_ranges=(), clipped=clipped,
                            expired=expired, schedule=schedule)
            spans.append(span)
        best_span = choose(spans)
        if best_span is not None or not allow_unmatched or not clean:
            return best_span
        return _leading_paragraph_span(text, *clean[0], maximum, clipped)
    blocks = pipe_atoms(text, _blocks(text, section.start, section.end), section.end)
    def fitting_blocks():
        for a, b in blocks:
            if b - a <= maximum:
                yield a, b
            elif b - a <= maximum + 2 and _HTML_TABLE_START_RE.match(text[a:b]):
                # The line parser owns the EOL. A complete table can fit
                # exactly when its line terminator lies outside the quote.
                body = text[a:b].rstrip("\r\n")
                if len(body) <= maximum and body.lower().endswith("</table>"):
                    yield a, a + len(body)

    eligible = fitting_blocks()
    # Short blocks precede equally good sentence windows, in source order.
    long_windows = (
        span for left, right in blocks if right - left > maximum
        for span in _source_windows(text, left, right, maximum, terms, auxiliary, plan,
                                    clipped=clipped, expired=expired)
    )
    winner = choose(chain(eligible, long_windows), blocks)
    if winner is None:
        if expired and expired():
            return None
        # Ordinary long prose may be clipped. Fences and tables remain indivisible.
        for left, right in blocks:
            if expired and expired():
                return None
            body = text[left:right]
            if _protected_blocks(body)[0] or "|" in body:
                continue
            found = _term_position(body, terms, auxiliary, plan=plan)
            if found is not None:
                return _leading_paragraph_span(text, left, right, maximum, clipped, focus=left + found)
        if allow_unmatched:
            return _leading_paragraph_span(text, section.start, section.end, maximum, clipped)
        return None
    return winner
