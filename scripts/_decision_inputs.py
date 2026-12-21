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


def _document(page, plan, stance):
    from local_crawler.query_intent import automatic_table_preview

    original = page["markdown"]
    kind = page.get("content_kind") or "body"
    body = original if kind == "plain_text" else automatic_table_preview(original)
    if body != original and (len(body) != len(original) or any(
        new != old and (new != " " or old in "\r\n") for old, new in zip(original, body)
    )):
        raise ValueError("invalid table mask")
    headings = " | ".join(m[1].strip() for m in re.finditer(
        r"(?m)^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", body[:12000]))
    title = page.get("title") or ""
    fields = {"title": title[:250], "headings": headings[:400], "content_kind": kind[:40]}
    size = 1960 - len(fields["title"]) - len(fields["headings"])
    fields["preview"] = _window(body, plan, size)
    if stance:
        fields["preview_truncated"] = (len(body) > size or len(title) > 250 or len(headings) > 400
                                       or body != original or page.get("full_text") is False)
    return fields


def _passage(row, plan, source):
    a, b = row["char_range"]
    if (type(a) is not int or type(b) is not int or not 0 <= a < b <= len(source.body)
            or row["content_sha256"] != source.content_sha256
            or row.get("raw_sha256", source.raw_sha256) != source.raw_sha256
            or row["text"] != source.body[a:b]):
        raise ValueError("invalid passage source")
    fields = {"char_range": [a, b], "text": _window(row["text"], plan, 900, passage=True),
              "heading_path": " > ".join(row.get("heading_path") or ())[:200]}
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
    for limit in (1200, 700, 400, 200, 100):
        if fits():
            break
        for row in rows:
            for key in _CLIPPABLE[kind]:
                row[key] = row[key][:limit]
    else:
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
    try:
        for index, item in enumerate(items):
            if kind == "documents":
                source = sources[item["url"]]
                if (item["markdown"] != source.body
                        or item["devdocs"].get("content_sha256") != source.content_sha256
                        or item["devdocs"].get("raw_sha256") != source.raw_sha256):
                    raise ValueError("invalid document version")
                fields = _document(item, plan, stance)
            elif kind == "passages":
                fields = _passage(item, plan, sources[item["url"]])
            else:
                fields = dict(title=(item.get("title") or "")[:250],
                              snippet=(item.get("snippet") or item.get("description") or "")[:400],
                              source_engine=(item.get("source_engine") or "")[:40])
            rows.append(dict(index=index, ref_id=f"{_PREFIX[kind]}_{chr(65 + index)}",
                             url=item["url"][:500], **fields))
        _bounded(rows, kind, intent, len(query) > 500)
    except (KeyError, TypeError, ValueError, AttributeError):
        # Even under bad input, preserve the intended question denominator.
        return InputPlan(kind, digest(query), digest(intent), "", len(items), 0, stance,
                         ("decision_source_unverified",))
    return InputPlan(kind, digest(query), digest(intent), digest(rows), len(rows),
                     len(items) - len(rows), stance, ())
