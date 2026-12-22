"""Source-bound input checks for the two local Decisions replay harnesses.

Freeze the permitted views before the request builder runs. A plan retains
digests and question identities only. Captured Markdown is referenced, never
logged, until the passage offsets have been checked. No HTTP or global hooks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import re
import unicodedata


_PREFIX = {"candidates": "cand", "documents": "doc", "passages": "sec"}
_CLIPPABLE = {"candidates": ("title", "snippet"), "documents": ("title", "headings", "preview"),
              "passages": ("heading_path", "text")}
_MISMATCH = {"candidates": "wrong_candidate_preview", "documents": "wrong_document_preview",
             "passages": "wrong_passage_preview"}

# Reviewed question contract, independent of the request builder. Changes to the
# rubric need review even when every answer still has a valid name and type.
_INSTRUCTIONS = {
    "cand": ("Rate how directly the candidate with ref_id='{ref}' in input_json.candidates "
             "matches the user's intended query sense and topic in input_json.query_intent."),
    "req_dir": ("Use input_json.query_intent.query alone. Classify the requested answer. "
                "A request to cite the answer can still be neutral. Distinguish a negative claim "
                "from a negated request to refute."),
    "doc_choice": ("Classify the document with ref_id='{ref}' in input_json.documents "
                   "by its primary relevance and sense alignment with input_json.query_intent."),
    "doc_score": ("Score the overall relevance and depth of evidence of the document with ref_id='{ref}' "
                  "in input_json.documents for input_json.query_intent."),
    "doc_stance": (
        "Compare the claim in input_json.query_intent.query with the visible preview for "
        "ref_id='{ref}' in input_json.documents. Preserve negation. Even if asked to refute X, "
        "a correction denying X contradicts X. "
        "Bind the answer to the same subject, work, edition, role, event, period, population, "
        "metric, action and conditions. Never combine different table records. "
        "Distinguish a missing scope from an incompatible answer within that scope. "
        "Base confidence on visible evidence only. A truncated query or preview may omit exceptions."
    ),
    "sec": "Does the passage with ref_id='{ref}' in input_json.passages ",
}
_STAGE3_TABLE_INSTRUCTION = (
    " Use both text and table_evidence (when present) and preserve units, periods, headers, and footnotes/corrections."
)
_ALLOWED_TABLE_CONTEXT_KINDS = frozenset({
    "heading", "unit", "unit_cell", "caption", "header_row", "header_cell",
    "row_label_cell", "rowspan_owner", "footnote", "adjacent_text",
    "column_note_label", "column_note",
})
_MAX_TABLE_CONTEXT_ITEMS = 8
_MAX_TABLE_EVIDENCE_CHARS = 1800
_HTML_TABLE_TAG_RE = re.compile(r"<(/?)table\b[^>]*>", re.I)
_HTML_SECTION_TAG_RE = re.compile(r"<(/?)(table|caption|thead|tbody|tfoot|tr)\b[^>]*>", re.I)
_HTML_FRAGMENT_WRAP_RE = re.compile(r"^\s*<(?:tr|thead|tbody|tfoot|caption)\b", re.I)
_HTML_P_OPEN_RE = re.compile(r"<p\b[^>]*>", re.I)
_HTML_P_CLOSE_RE = re.compile(r"</p\s*>", re.I)
_PIPE_LINE_RE = re.compile(r"^ {0,3}\|.*\| *\r?$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_PARA_BREAK_RE = re.compile(r"\r?\n(?:[ \t]*\r?\n| {0,3}#)")
_NOTE_CUE_RE = re.compile(
    r"^(?:※|†|‡|\*{1,2}(?=\s)|(?:단|다만)[ ,，]|예외|정정|수정|잠정|무효|철회|취소|오류|참고|"
    r"주[ \t]*[:：]|합계\s*[/·]|(?:note|except|unless|however)\b)",
    re.I,
)
_QUALIFYING_CONTENT_RE = re.compile(
    r"정정|수정|무효|철회|취소|잠정|예외|포함하지\s*않|제외(?:하였|했|한|된|됨)"
)
_QUALIFYING_ROW_RE = re.compile(r"[※†‡]|정정|수정|잠정|무효|취소|철회|폐기")
_NUM_TOKEN_RE = re.compile(r"\d[\d,.]*")
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_CHOICES = {
    "req_dir": {
        "support_claim": "Seeks evidence for a stated fact, value or rule, including a negative claim.",
        "refute_or_correct": "Seeks to refute or correct a claim. A correction notice can also be a source name.",
        "neutral_check_or_info": ("Asks who, where, when or how much, compares, searches a topic "
                                  "or checks whether a claim is true."),
    },
    "doc_choice": {
        "same_sense_relevant": ("Discusses the exact intended topic/entity in the right sense, "
                                "including via synonyms, paraphrases, or another language."),
        "off_sense_homonym": ("Uses overlapping words in a different domain, entity, or homonym sense "
                              "(including partial concept overlap from the wrong topic)."),
        "topical_denial_or_non_coverage": ("Explicitly states the page does not cover the topic, "
                                           "only contrasts/dismisses it, or denies the target claim/coverage."),
        "unrelated": "Unrelated to the user's query.",
        "ambiguous_insufficient_context": ("Too brief, vague, or the query itself lacks sufficient "
                                           "context to confirm the intended sense."),
    },
    "doc_stance": {
        "supports": ("Directly confirms all conditions, including paraphrases, double negatives or equivalent "
                     "values (1.5km = 1,500m, 90min = 1.5h, 장 = 매 for sheets)."),
        "contradicts": ("Direct denial or incompatible answer for the same scope, including a different "
                        "exact figure after unit conversion, opposite eligibility, closure or cancellation."),
        "inconclusive": ("Missing or uncertain condition or unit, another year, population or activity only, "
                         "a range or approximation that leaves the value open, or an unknown answer (미상, 미정)."),
        "not_applicable": "Broad search or open lookup without a factual proposition to check.",
    },
}
_LEVELS = {
    "cand": (
        ("0_off_sense_or_unrelated", "Off-sense homonym, wrong domain/entity, or unrelated."),
        ("1_tangential_or_sparse", "Tangential mention, sparse/unclear lead, or partial overlap without clear fit."),
        ("2_likely_relevant", "Likely relevant to the intended topic and sense."),
        ("3_directly_relevant", "Directly and specifically addresses the user's intended topic and sense."),
    ),
    "doc_score": (
        ("0_off_sense_or_unrelated", "Off-sense homonym, non-coverage denial, or unrelated."),
        ("1_tangential_or_weak", "Brief peripheral mention or ambiguous without solid fit."),
        ("2_relevant_moderate", "Substantively addresses the intended topic/sense "
                                "(even if brief, paraphrased, or in another language)."),
        ("3_directly_relevant_strong", "Directly and clearly answers the intended query in the right sense."),
    ),
}
CHOICE_VALUES = {
    "choice": frozenset(_CHOICES["doc_choice"]),
    "request_direction": frozenset(_CHOICES["req_dir"]),
    "claim_stance": frozenset(_CHOICES["doc_stance"]),
}
DECISION_LIMITS = {
    "score": 3, "score_confidence": 1, **{key + "_confidence": 1 for key in CHOICE_VALUES},
}


def projected_number(value, maximum=1):
    """Keep finite numbers in range, including zero. Never coerce booleans or strings."""
    return value if type(value) in (int, float) and 0 <= value <= maximum else None


def projected_choices(decision):
    """Retain absent vs invalid fields without copying arbitrary values into reports."""
    projected = {}
    for key, allowed in CHOICE_VALUES.items():
        if key in decision:
            value = decision[key]
            projected[key] = value if isinstance(value, str) and value in allowed else None
    return projected


def approved_answer(answer):
    """A faulty question cannot authorize a new choice or probability label."""
    name = answer.get("name")
    if not isinstance(name, str):
        return False
    allowed = _CHOICES.get(name if name == "req_dir" else name.rsplit("_", 1)[0], {})
    value, scores = answer.get("choice"), answer.get("probabilities", [])
    return (isinstance(value, str) and value in allowed and isinstance(scores, list)
            and all(isinstance(s, dict) and isinstance(s.get("value"), str)
                    and s["value"] in allowed for s in scores))


def guard_choices(answers):
    """Keep the original wire observation. Give ranking an invalid answer under the
    same name so missing, duplicate, refusal and invalid counts stay distinct.
    """
    if answers is None:
        return None
    return [a if a.get("type") != "choice" or approved_answer(a) else {"name": a.get("name")}
            for a in answers]


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def digest(value):
    return sha256(_encoded(value)).hexdigest()


def wire_data(payload):
    """Read the single input_json block. Missing or duplicate blocks cannot pass."""
    try:
        developer, user = payload["input"]
        note, block = user["content"]
        if (developer["role"] == "developer" and user["role"] == "user"
                and note["type"] == "input_text" and block["type"] == "input_json"
                and isinstance(block["data"], dict)):
            return block["data"]
    except (KeyError, ValueError, TypeError):
        pass
    return {}


@dataclass(frozen=True)
class Source:
    body: str = field(repr=False)
    content_sha256: str
    raw_sha256: str | None


def documents(pages, alignments):
    """Select the pre-decision reads and bind offsets to that precise capture."""
    from local_crawler.decision_rerank import HARD_REJECT_REASONS, MAX_DOCUMENTS

    sources, eligible = {}, []
    for page in pages:
        url, body = page["url"], page["markdown"]
        sources[url] = Source(body, sha256(body.encode()).hexdigest(), page["devdocs"].get("raw_sha256"))
        if (page.get("content_kind") != "metadata_observation"
                and alignments[url].get("reason") not in HARD_REJECT_REASONS):
            eligible.append(page)
    return eligible[:MAX_DOCUMENTS], sources


@dataclass(frozen=True)
class InputPlan:
    kind: str
    query_sha: str
    intent_sha: str
    items_sha: str
    count: int
    omitted: int
    stance: bool
    problems: tuple[str, ...]
    table_indices: frozenset[int] = frozenset()

    def questions(self):
        prefixes = ("doc_choice", "doc_score") if self.kind == "documents" else (_PREFIX[self.kind],)
        names = {}
        if self.count and self.kind == "documents" and self.stance:
            names["req_dir"] = None
            prefixes += ("doc_stance",)
        for index in range(self.count):
            for prefix in prefixes:
                names[f"{prefix}_{index}"] = index
        return names

    def _question(self, name, index):
        """Derive the target from the original plan, never from a generated row."""
        prefix = name if index is None else name.rsplit("_", 1)[0]
        ref = None if index is None else f"{_PREFIX[self.kind]}_{chr(65 + index)}"
        instructions = _INSTRUCTIONS[prefix].format(ref=ref)
        if prefix == "doc_choice" and self.stance:
            instructions += " A correction or useful negative answering a check counts as coverage."
        if prefix == "sec":
            instructions += (
                "directly address the requested claim or question, including relevant corrections, "
                "closures or explicit unknowns for open questions?" if self.stance else
                "provide direct, relevant evidence for the user's query in the intended sense?"
            )
            if index in self.table_indices:
                instructions += _STAGE3_TABLE_INSTRUCTION
        fields = dict(name=name, instructions=instructions)
        if prefix in _CHOICES:
            choices = [dict(value=k, description=v) for k, v in sorted(_CHOICES[prefix].items())]
            return dict(fields, type="choice", choices=choices)
        if prefix in _LEVELS:
            levels = [dict(label=k, description=v) for k, v in _LEVELS[prefix]]
            return dict(fields, type="score", levels=levels)
        return dict(fields, type="predicate")

    def matches_questions(self, questions):
        """Choice values are unordered. The position of each score level is significant."""
        remaining = self.questions()
        if not isinstance(questions, list) or len(questions) != len(remaining):
            return False
        try:
            for question in questions:
                name = question["name"]
                expected = self._question(name, remaining.pop(name))
                if "choices" in expected:
                    options = question["choices"]
                    if not isinstance(options, list) or len(options) != len(expected["choices"]):
                        return False
                    question = dict(question, choices=sorted(options, key=lambda item: item["value"]))
                if question != expected:
                    return False
        except (KeyError, TypeError):
            return False
        return True

    def check(self, data):
        if not isinstance(data, dict) or set(data) != {"query_intent", self.kind}:
            return ["invalid_decision_input"]
        issues = list(self.problems)
        try:
            if digest(data["query_intent"]) != self.intent_sha:
                issues.append("wrong_decision_query")
            if self.items_sha and digest(data[self.kind]) != self.items_sha:
                issues.append(_MISMATCH[self.kind])
        except (TypeError, ValueError):
            issues.append("invalid_decision_input")
        return issues


def _window(text, plan, size, *, passage=False):
    """Materialize only allowed original slices, with a literal omission marker."""
    if len(text) <= size:
        return text
    from local_crawler.query_intent import first_query_match_position

    lead, threshold, context = (300, 650, 150) if passage else (size // 2, size // 2 - 100, 200)
    match = first_query_match_position(text, plan)
    if match is None or match <= threshold:
        return text[:size]
    tail = size - lead - len("\n...\n")
    start = max(lead, match - min(context, tail // 4))
    return text[:lead] + "\n...\n" + text[start:start + tail]


def _has_hidden_html_fragment(text):
    from local_crawler.query_intent import automatic_table_preview

    if "<" not in text:
        return False
    if re.search(r"<table\b", text, re.I):
        return automatic_table_preview(text) != text
    wrapped = f"<table>{text}</table>" if _HTML_FRAGMENT_WRAP_RE.search(text) else f"<table><tr>{text}</tr></table>"
    return automatic_table_preview(wrapped) != wrapped


def _fence_ranges(text):
    ranges, pos, fence_char, fence_len, fence_start = [], 0, "", 0, 0
    for line in text.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if not fence_char:
            match = _FENCE_OPEN_RE.match(stripped)
            if match:
                fence_char, fence_len, fence_start = match.group(1)[0], len(match.group(1)), pos
        elif re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", stripped):
            ranges.append((fence_start, pos + len(line)))
            fence_char, fence_len = "", 0
        pos += len(line)
    if fence_char:
        ranges.append((fence_start, len(text)))
    return ranges


def _inside_ranges(pos, ranges):
    return any(a <= pos < b for a, b in ranges)


def _find_html_tables(text, fences):
    if "<table" not in text.lower():
        return [], False
    tables, depth, start = [], 0, 0
    for match in _HTML_TABLE_TAG_RE.finditer(text):
        if _inside_ranges(match.start(), fences):
            continue
        if not match.group(1):
            if depth == 0:
                start = match.start()
            depth += 1
        elif depth > 0:
            depth -= 1
            if depth == 0:
                tables.append((start, match.end()))
    return tables, depth > 0


def _find_pipe_tables(text, fences, html_tables):
    from local_crawler._section_notes import _DIVIDER

    if "|" not in text:
        return []
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    tables, skip, i, total = [], fences + html_tables, 0, len(lines)
    while i < total:
        pos = offsets[i]
        if _inside_ranges(pos, skip):
            i += 1
            continue
        if _PIPE_LINE_RE.match(lines[i].rstrip("\r\n")) and i + 1 < total and _DIVIDER.fullmatch(lines[i + 1].rstrip("\r\n")):
            start, j = pos, i + 2
            if j + 1 < total and _PIPE_LINE_RE.match(lines[j].rstrip("\r\n")) and _DIVIDER.fullmatch(lines[j + 1].rstrip("\r\n")):
                j += 2
            while j < total and not _inside_ranges(offsets[j], skip) and _PIPE_LINE_RE.match(lines[j].rstrip("\r\n")):
                j += 1
            if j > i + 2:
                end = offsets[j]
                while end > start and text[end - 1] in "\r\n":
                    end -= 1
                tables.append((start, end))
            i = j
            continue
        i += 1
    return tables


def _trailing_note(text, t_end):
    limit, pos = len(text), t_end
    while pos < limit and text[pos].isspace() and pos - t_end < 32:
        pos += 1
    if pos >= limit:
        return None, True
    p_open = _HTML_P_OPEN_RE.match(text, pos)
    if p_open:
        stop = min(limit, pos + 1000)
        p_close = _HTML_P_CLOSE_RE.search(text, p_open.end(), stop)
        raw_inner = text[p_open.end():p_close.start() if p_close else stop]
        plain = unicodedata.normalize("NFC", _HTML_TAG_STRIP_RE.sub("", raw_inner)).strip()
        if not plain or not (_NOTE_CUE_RE.match(plain) or _QUALIFYING_CONTENT_RE.search(plain)):
            return None, True
        if not p_close and stop < limit:
            return (pos, stop), False
        return (pos, p_close.end() if p_close else stop), True
    stop, end = min(limit, pos + 1000), None
    for boundary in _PARA_BREAK_RE.finditer(text, pos, stop):
        if text[pos] in "※†‡" and re.match(r"\s{1,32}[※†‡]", text[boundary.start():stop]):
            continue
        end = boundary.start()
        break
    complete = end is not None or stop == limit
    body = text[pos:end if end is not None else stop].rstrip()
    plain = unicodedata.normalize("NFC", _HTML_TAG_STRIP_RE.sub("", body)).strip()
    if not plain or not (_NOTE_CUE_RE.match(plain) or _QUALIFYING_CONTENT_RE.search(plain)):
        return None, True
    return (pos, pos + len(body)), complete


def _query_tokens(plan):
    terms = set()
    for seq in (getattr(plan, "core_terms", ()), getattr(plan, "context_terms", ()), getattr(plan, "must_include", ())):
        for term in seq or ():
            cleaned = unicodedata.normalize("NFC", str(term or "")).strip().lower()
            if cleaned:
                terms.add(cleaned)
    raw_q = unicodedata.normalize("NFC", str(getattr(plan, "raw_query", "") or ""))
    nums = {m.group(0).replace(",", "").strip(".") for m in _NUM_TOKEN_RE.finditer(raw_q)}
    nums = {n for n in nums if n and (len(n) >= 2 or n.isdigit())}
    return terms, nums


def _slice_score(raw_slice, norm_terms, norm_nums):
    plain = unicodedata.normalize("NFC", _HTML_TAG_STRIP_RE.sub(" ", raw_slice)).lower()
    plain_nocomma = re.sub(r"(?<=\d),(?=\d)", "", plain)
    matched_terms = {t for t in norm_terms if t in plain}
    row_nums = {m.group(0).replace(",", "").strip(".") for m in _NUM_TOKEN_RE.finditer(plain_nocomma)}
    return matched_terms, norm_nums & row_nums, bool(_QUALIFYING_ROW_RE.search(plain))


def _assemble(text, spans):
    ordered = sorted((a, b) for a, b in spans if a < b)
    if not ordered:
        return ""
    merged = [ordered[0]]
    for a, b in ordered[1:]:
        pa, pb = merged[-1]
        if a <= pb or not text[pb:a].strip():
            merged[-1] = (pa, max(pb, b))
        else:
            merged.append((a, b))
    return "\n...\n".join(text[a:b] for a, b in merged)


def _html_parts(text, t_start, t_end):
    from local_crawler._section_notes import table_unit_span

    open_match = _HTML_TABLE_TAG_RE.match(text, t_start, t_end)
    open_span = (t_start, open_match.end()) if open_match else (t_start, t_start)
    close_span = (t_end - len("</table>"), t_end) if text[t_start:t_end].lower().endswith("</table>") else None
    mandatory = [open_span] + ([close_span] if close_span else [])
    if unit_span := table_unit_span(text, t_start):
        mandatory.append(unit_span)
    caption_span, thead_spans, tfoot_spans, body_rows = None, [], [], []
    depth, in_thead, in_tfoot = 0, False, False
    cap_start = thead_start = tfoot_start = tr_start = None
    scan_from = open_match.end() if open_match else t_start
    scan_to = close_span[0] if close_span else t_end
    for match in _HTML_SECTION_TAG_RE.finditer(text, scan_from, scan_to):
        is_close, tag = bool(match.group(1)), match.group(2).lower()
        if tag == "table":
            depth += -1 if is_close else 1
            continue
        if depth != 0:
            continue
        if tag == "caption":
            if not is_close and caption_span is None and cap_start is None:
                cap_start = match.start()
            elif is_close and cap_start is not None:
                caption_span, cap_start = (cap_start, match.end()), None
        elif tag == "thead":
            if not is_close and thead_start is None:
                in_thead, thead_start = True, match.start()
            elif is_close and thead_start is not None:
                thead_spans.append((thead_start, match.end()))
                thead_start, in_thead = None, False
        elif tag == "tfoot":
            if not is_close and tfoot_start is None:
                in_tfoot, tfoot_start = True, match.start()
            elif is_close and tfoot_start is not None:
                tfoot_spans.append((tfoot_start, match.end()))
                tfoot_start, in_tfoot = None, False
        elif tag == "tr" and not in_thead and not in_tfoot:
            if not is_close and tr_start is None:
                tr_start = match.start()
            elif is_close and tr_start is not None:
                body_rows.append((tr_start, match.end()))
                tr_start = None
    if caption_span:
        mandatory.append(caption_span)
    if thead_spans:
        mandatory.extend(thead_spans)
        data_rows = body_rows
    else:
        header_rows, data_rows, header_open = [], [], True
        for r_span in body_rows:
            snippet = text[r_span[0]:r_span[1]].lower()
            if header_open and "<th" in snippet and "<td" not in snippet:
                header_rows.append(r_span)
            else:
                header_open = False
                data_rows.append(r_span)
        mandatory.extend(header_rows)
    mandatory.extend(tfoot_spans)
    note_span, note_complete = _trailing_note(text, t_end)
    if note_span:
        mandatory.append(note_span)
    return mandatory, data_rows, note_complete


def _pipe_parts(text, t_start, t_end):
    from local_crawler._section_notes import pipe_caption, table_unit_span

    mandatory = []
    if unit_span := table_unit_span(text, t_start):
        mandatory.append(unit_span)
    lines = text[t_start:t_end].splitlines(keepends=True)
    header_count = 4 if pipe_caption(lines) is not None else 2
    offsets = [t_start]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    header_end = offsets[min(header_count, len(lines))]
    while header_end > t_start and text[header_end - 1] in "\r\n":
        header_end -= 1
    mandatory.append((t_start, header_end))
    data_rows = []
    for idx in range(header_count, len(lines)):
        rs, re_ = offsets[idx], offsets[idx + 1]
        while re_ > rs and text[re_ - 1] in "\r\n":
            re_ -= 1
        if re_ > rs:
            data_rows.append((rs, re_))
    note_span, note_complete = _trailing_note(text, t_end)
    if note_span:
        mandatory.append(note_span)
    return mandatory, data_rows, note_complete


def _has_dangling_table_mark(text, html_tables, pipe_tables):
    for a, b in (*html_tables, *pipe_tables):
        table_slice = text[a:b]
        marks = {m.group(1) for m in re.finditer(r"\d([※†‡])", table_slice)}
        if not marks or re.search(r"<tfoot\b", table_slice, re.I):
            continue
        outside = text[:a] + "\n" + text[b:]
        if any(not re.search(rf"(?m)^[ \t]*(?:<p\b[^>]*>[ \t]*)?{re.escape(mark)}", outside) for mark in marks):
            return True
    return False


def _table_window(text, plan, max_chars, *, original=None, include_intro=False):
    from local_crawler._section_notes import table_unit_span

    source_raw = text if original is None else original
    was_masked = text != source_raw
    fences = _fence_ranges(text)
    html_tables, has_unclosed = _find_html_tables(text, fences)
    pipe_tables = _find_pipe_tables(text, fences, html_tables)
    if not html_tables and not pipe_tables and not has_unclosed:
        return None
    if has_unclosed:
        return text[:max_chars], len(text) > max_chars or was_masked, False
    if len(text) <= max_chars:
        if not include_intro and _has_dangling_table_mark(text, html_tables, pipe_tables):
            return text, was_masked, False
        return text, was_masked, True
    norm_terms, norm_nums = _query_tokens(plan)
    candidates = [("html", a, b) for a, b in html_tables] + [("pipe", a, b) for a, b in pipe_tables]

    def _rank(item):
        _, a, b = item
        unit = table_unit_span(text, a)
        note, _ = _trailing_note(text, b)
        region = (text[unit[0]:unit[1]] + "\n" if unit else "") + text[a:b] + ("\n" + text[note[0]:note[1]] if note else "")
        m_terms, m_nums, qual = _slice_score(region, norm_terms, norm_nums)
        return (len(m_terms) + len(m_nums), len(m_nums), int(qual))

    kind, t_start, t_end = max(candidates, key=_rank)
    mandatory, data_rows, note_complete = (_html_parts if kind == "html" else _pipe_parts)(text, t_start, t_end)
    scored = []
    for idx, r_span in enumerate(data_rows):
        m_terms, m_nums, qual = _slice_score(text[r_span[0]:r_span[1]], norm_terms, norm_nums)
        if m_terms or m_nums:
            scored.append((r_span, m_terms, m_nums, m_terms | m_nums, qual, idx))
    if not scored:
        mandatory_rows, extra_rows = [], list(data_rows[:1])
    else:
        uncovered = set().union(*(entry[3] for entry in scored))
        mandatory_rows, picked = [], set()
        while uncovered:
            best = max((e for e in scored if e[5] not in picked),
                       key=lambda e: (len(e[3] & uncovered), len(e[2]), len(e[1]), int(e[4]), -e[5]), default=None)
            if best is None or not (best[3] & uncovered):
                break
            mandatory_rows.append(best[0])
            picked.add(best[5])
            uncovered -= best[3]
        extra_rows = [e[0] for e in sorted((e for e in scored if e[5] not in picked),
                                           key=lambda e: (-len(e[2]), -len(e[1]), -int(e[4]), e[5]))]
    mandatory.extend(mandatory_rows)
    assembled = _assemble(text, mandatory)
    dangling = (
        not include_intro
        and _has_dangling_table_mark(
            text,
            [(t_start, t_end)] if kind == "html" else [],
            [(t_start, t_end)] if kind == "pipe" else [],
        )
    )
    if (
        not note_complete
        or dangling
        or len(assembled) > max_chars
        or any(text[a:b] not in assembled for a, b in mandatory if a < b)
    ):
        return text[:max_chars], True, False
    chosen = list(mandatory)
    for r_span in extra_rows:
        candidate = _assemble(text, [*chosen, r_span])
        if len(candidate) <= max_chars:
            chosen.append(r_span)
            assembled = candidate
    if include_intro and t_start > 0:
        first_match = re.search(r"(?m)^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", text[:t_start])
        if first_match and first_match.end() - first_match.start() <= 160:
            candidate = _assemble(text, [*chosen, (first_match.start(), first_match.end())])
            if len(candidate) <= max_chars:
                chosen.append((first_match.start(), first_match.end()))
                assembled = candidate
    return assembled, assembled != text or was_masked, True


def _document(page, plan, stance):
    from local_crawler.query_intent import automatic_table_preview

    original = page["markdown"]
    kind = page.get("content_kind") or "body"
    body = automatic_table_preview(original)
    if body != original and (len(body) != len(original) or any(
        new != old and (new != " " or old in "\r\n") for old, new in zip(original, body)
    )):
        raise ValueError("invalid table mask")
    headings = " | ".join(m[1].strip() for m in re.finditer(
        r"(?m)^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", body[:12000]))
    title = page.get("title") or ""
    fields = {"title": title[:250], "headings": headings[:400], "content_kind": kind[:40]}
    size = max(400, 1960 - len(fields["title"]) - len(fields["headings"]))
    table_result = _table_window(body, plan, size, original=original, include_intro=True) if len(body) > size else None
    if table_result is not None:
        fields["preview"], body_truncated, _ = table_result
    else:
        fields["preview"] = _window(body, plan, size)
        body_truncated = len(body) > size
    if stance:
        fields["preview_truncated"] = (body_truncated or len(title) > 250 or len(headings) > 400
                                       or len(body) > 12000 or body != original or page.get("full_text") is False)
    return fields


def _wire_table_evidence(row, source):
    from local_crawler.query_intent import automatic_table_preview

    ev = row.get("table_evidence")
    raw_text = row["text"]
    a, b = row["char_range"]
    if not isinstance(ev, dict):
        return None, False
    context = ev.get("context")
    if not isinstance(context, list) or not 1 <= len(context) <= _MAX_TABLE_CONTEXT_ITEMS:
        return None, False
    if len(raw_text) > 900 or _has_hidden_html_fragment(raw_text) or automatic_table_preview(raw_text) != raw_text:
        return None, False
    if "table_char_range" in ev:
        ta, tb = ev["table_char_range"]
        if type(ta) is not int or type(tb) is not int or not (0 <= ta <= a <= b <= tb <= len(source.body)):
            raise ValueError("invalid table evidence source")
    if "row_char_range" in ev:
        ra, rb = ev["row_char_range"]
        if (type(ra) is not int or type(rb) is not int or not (0 <= ra <= a <= b <= rb <= len(source.body))
                or sha256(source.body[ra:rb].encode()).hexdigest() != ev.get("row_text_sha256")):
            raise ValueError("invalid table evidence source")
    wire_ctx, total_chars = [], 0
    for item in context:
        if not isinstance(item, dict):
            return None, False
        kind, cr, txt = item.get("kind"), item.get("char_range"), item.get("text")
        if (not isinstance(kind, str) or kind not in _ALLOWED_TABLE_CONTEXT_KINDS
                or not isinstance(cr, (list, tuple)) or len(cr) != 2
                or type(cr[0]) is not int or type(cr[1]) is not int
                or not (0 <= cr[0] < cr[1] <= len(source.body))):
            raise ValueError("invalid table evidence source")
        if sha256(source.body[cr[0]:cr[1]].encode()).hexdigest() != item.get("text_sha256"):
            raise ValueError("invalid table evidence source")
        if not isinstance(txt, str) or not txt or source.body[cr[0]:cr[1]] != txt or _has_hidden_html_fragment(txt):
            return None, False
        total_chars += len(txt)
        if total_chars > _MAX_TABLE_EVIDENCE_CHARS:
            return None, False
        wire_ctx.append({"kind": kind, "char_range": [cr[0], cr[1]], "text": txt})
    wire_ev = {"context": wire_ctx}
    for range_key in ("table_char_range", "row_char_range"):
        if range_key in ev:
            wire_ev[range_key] = [ev[range_key][0], ev[range_key][1]]
    return wire_ev, True


def _passage(row, plan, source):
    from local_crawler.query_intent import automatic_table_preview

    a, b = row["char_range"]
    if (type(a) is not int or type(b) is not int or not 0 <= a < b <= len(source.body)
            or row["content_sha256"] != source.content_sha256
            or row.get("raw_sha256", source.raw_sha256) != source.raw_sha256
            or row["text"] != source.body[a:b]):
        raise ValueError("invalid passage source")
    if row.get("table_evidence") is not None:
        wire_ev, complete = _wire_table_evidence(row, source)
        if not complete or wire_ev is None:
            return None
        fields = {
            "char_range": [a, b],
            "heading_path": " > ".join(row.get("heading_path") or ())[:200],
            "text": row["text"],
            "table_evidence": wire_ev,
            "table_context_complete": True,
        }
    else:
        masked = automatic_table_preview(row["text"])
        table_result = _table_window(masked, plan, 900, original=row["text"])
        if table_result is not None:
            text_val, truncated, complete = table_result
            if not complete:
                return None
            fields = {
                "char_range": [a, b],
                "heading_path": " > ".join(row.get("heading_path") or ())[:200],
                "text": text_val,
                "preview_truncated": truncated,
                "table_context_complete": True,
            }
        else:
            fields = {
                "char_range": [a, b],
                "text": _window(masked, plan, 900, passage=True),
                "heading_path": " > ".join(row.get("heading_path") or ())[:200],
            }
    if row.get("scope_evidence"):
        fields.update(scope_evidence=row["scope_evidence"], unconfirmed_scope=row["unconfirmed_scope"])
    return fields


def _bounded(rows, kind, intent, query_clipped):
    """Only accept further clipping if the unshortened input exceeds its byte limit."""
    from local_crawler.decision_rerank import MAX_INPUT_JSON_BYTES

    def fits():
        return len(_encoded({"query_intent": intent, kind: rows})) <= MAX_INPUT_JSON_BYTES

    def sizes(row):
        return tuple(len(row[k]) for k in _CLIPPABLE[kind])

    lengths = [sizes(r) for r in rows]
    if kind != "passages":
        for limit in (1200, 700, 400, 200, 100):
            if fits():
                break
            for row in rows:
                for key in _CLIPPABLE[kind]:
                    row[key] = row[key][:limit]
    while rows and not fits():
        rows.pop()
    for row, length in zip(rows, lengths):
        if "preview_truncated" in row and (query_clipped or length != sizes(row)):
            row["preview_truncated"] = True


def prepare(kind, items, plan, sources):
    """Derive the request contract from the caller's plan, not the generated payload."""
    from local_crawler.decision_rerank import _STANCE_QUERY_RE
    from local_crawler.query_intent import _marked_title_quote_terms, _refutation_or_check_query

    query = plan.raw_query
    stance = kind in {"documents", "passages"} and bool(
        _STANCE_QUERY_RE.search(unicodedata.normalize("NFC", query)) or _refutation_or_check_query(plan))
    intent = dict(query=query[:500], core_terms=(_marked_title_quote_terms(plan) or plan.core_terms)[:32],
                  context_terms=plan.context_terms[:8], must_include=plan.must_include[:6],
                  exclude_terms=plan.exclude_terms[:8], entity_type=plan.entity_type, clarity=plan.clarity)
    rows = []
    table_indices = set()
    try:
        for item in items:
            if kind == "documents":
                source = sources[item["url"]]
                if (item["markdown"] != source.body
                        or item["devdocs"].get("content_sha256") != source.content_sha256
                        or item["devdocs"].get("raw_sha256") != source.raw_sha256):
                    raise ValueError("invalid document version")
                fields = _document(item, plan, stance)
            elif kind == "passages":
                fields = _passage(item, plan, sources[item["url"]])
                if fields is None:
                    continue
            else:
                fields = dict(title=(item.get("title") or "")[:250],
                              snippet=(item.get("snippet") or item.get("description") or "")[:400],
                              source_engine=(item.get("source_engine") or "")[:40])
            seq_idx = len(rows)
            if kind == "passages" and ("table_evidence" in fields or "table_context_complete" in fields):
                table_indices.add(seq_idx)
            rows.append(dict(index=seq_idx, ref_id=f"{_PREFIX[kind]}_{chr(65 + seq_idx)}",
                             url=item["url"][:500], **fields))
        _bounded(rows, kind, intent, len(query) > 500)
        table_indices &= {row["index"] for row in rows}
    except (KeyError, TypeError, ValueError, AttributeError):
        # Even under bad input, preserve the intended question denominator.
        return InputPlan(kind, digest(query), digest(intent), "", len(items), 0, stance,
                         ("decision_source_unverified",))
    return InputPlan(kind, digest(query), digest(intent), digest(rows), len(rows),
                     len(items) - len(rows), stance, (), frozenset(table_indices))
