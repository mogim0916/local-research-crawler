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
        if self.count and self.stance:
            names["req_dir"] = None
            prefixes += ("doc_stance",)
        for index in range(self.count):
            for prefix in prefixes:
                names[f"{prefix}_{index}"] = index
        return names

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
    stance = kind == "documents" and bool(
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
