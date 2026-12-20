"""Integrity checks for the local intent-scale fixtures and optional model calls.

This benchmark labels whole documents. It supplies no passage, table, stance or
condition-specific semantic gold. Invalid source bindings never earn credit.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import math
import re

LABELS = ("relevant", "irrelevant", "ambiguous")
HINTS = ("context", "must_include", "exclude_terms", "entity_type")
OPTIONS = (*HINTS, "max_pages", "max_sections", "max_chars_per_section", "sources", "language")
CONDITIONS = ("default", "host_hint")
STAGES = ("stage1_candidates", "stage2_documents", "stage3_sections")


class InvalidFixture(ValueError):
    """Static diagnostic safe to include in the CLI report."""


def fingerprint(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


def query_plan(query, args):
    from local_crawler.query_intent import build_query_plan

    return build_query_plan(query, **{k: args[k] for k in HINTS if k in args}).as_dict()


def validate_queries(queries, validate_urls):
    """Check even filtered-out inputs before enabling model access."""
    ids = set()
    if not isinstance(queries, list) or not queries:
        raise InvalidFixture("empty query list")
    for query in queries:
        qid = query["id"]
        if not isinstance(qid, str) or not qid.strip() or qid != qid.strip() or qid in ids:
            raise InvalidFixture("invalid or duplicate query ID")
        ids.add(qid)
        candidates = query["candidates"]
        if not isinstance(candidates, list) or not candidates:
            raise InvalidFixture("empty candidate list")
        validate_urls(candidates, case_id=qid)
        if any(not isinstance(query.get(k), str) or not query[k].strip()
               for k in ("query", "genre", "stratum")):
            raise InvalidFixture("invalid query metadata")
        for doc in candidates:
            if doc.get("label") not in LABELS:
                raise InvalidFixture("invalid document label")
            if not isinstance(doc.get("title"), str) or not doc["title"].strip():
                raise InvalidFixture("missing document title")
            if "json_record" not in doc and (
                not isinstance(doc.get("markdown"), str) or not doc["markdown"].strip()
            ):
                raise InvalidFixture("missing fixture body")
            for key, value in doc.items():
                if key.startswith("hard_constraint") and (type(value) is not bool or key not in {
                    "hard_constraint", "hard_constraint_default", "hard_constraint_host_hint"
                }):
                    raise InvalidFixture("invalid exclusion")
        if "default_args" not in query or any(
            k.endswith("_args") and k.removesuffix("_args") not in CONDITIONS for k in query
        ):
            raise InvalidFixture("unknown or missing evaluation condition")
        for condition in CONDITIONS:
            if condition + "_args" not in query:
                continue
            args = query[condition + "_args"]
            if not isinstance(args, dict) or args.keys() - set(OPTIONS):
                raise InvalidFixture("invalid evaluation options")
            for field, lo, hi in (("max_pages", 1, 5), ("max_sections", 1, 10),
                                  ("max_chars_per_section", 500, 10000)):
                if field in args and (type(args[field]) is not int or not lo <= args[field] <= hi):
                    raise InvalidFixture("invalid evaluation limits")
            sources = args.get("sources", ["web"])
            if (not isinstance(sources, list) or not sources or len(set(sources)) != len(sources)
                    or not set(sources) <= {"web", "met", "primary_sources"}):
                raise InvalidFixture("invalid fixture sources")
            for doc in candidates:
                engine = doc.get("source_engine", "web")
                source = "primary_sources" if engine in {"internetarchive", "loc"} else engine
                if source not in sources or (engine == "met" and "objectID" not in doc.get("json_record", {})):
                    raise InvalidFixture("fixture source mismatch")
            query_plan(query["query"], args)


def _range(value, length):
    return (isinstance(value, list) and len(value) == 2 and all(type(i) is int for i in value)
            and 0 <= value[0] < value[1] <= length)


def _span_matches(item, body, limit):
    span = item.get("char_range")
    outer = item.get("section_char_range", span)
    if (not _range(span, len(body)) or not _range(outer, len(body))
            or not outer[0] <= span[0] < span[1] <= outer[1] or span[1] - span[0] > limit):
        return False
    if "heading_path" in item:
        headings = {}
        for match in re.finditer(r"(?m)^(#{1,6})[ \t]+(.+)$", body):
            if match.start() > span[0]:
                break
            depth = len(match[1])
            headings = {k: v for k, v in headings.items() if k < depth}
            headings[depth] = match[2].strip()
        if item["heading_path"] != list(headings.values()):
            return False
    text = body[slice(*span)]
    # The scale fixtures provide plain prose and records only. A supplied
    # table/label is unsupported, even if its text occurs elsewhere on the page.
    return (bool(text.strip()) and item.get("text") == text
            and ("text_sha256" not in item or item["text_sha256"] == sha256(text.encode()).hexdigest())
            and "table_evidence" not in item
            and item.get("table_structure", "source_extraction") == "source_extraction")


def _source_matches(row, key, digest, raw, stamp, *, required):
    from local_crawler.network import normalize_url

    for field in ("url", "final_url", "response_url", "requested_url", "canonical_url"):
        if field in row and normalize_url(row[field]) != key:
            return False
    for field, expected in (("content_sha256", digest), ("raw_sha256", raw), ("retrieved_at", stamp)):
        if (required or field in row) and (not expected or row.get(field) != expected):
            return False
    return row.get("semantic_truth_verified", False) is False


def _eligible(row):
    return (row.get("quote_eligible", True) is True
            and row.get("navigation_only", False) is False and not row.get("quote_omission_reason")
            and row.get("intent_alignment", {}).get("navigation_only", False) is False
            and row.get("intent_alignment", {}).get("semantic_truth_verified", False) is False)


def _indexed(rows):
    from local_crawler.network import normalize_url

    grouped = defaultdict(list)
    for row in rows:
        grouped[normalize_url(row["url"])].append(row)
    return grouped


def _archive_matches(row, saved, digest, strict):
    if row.get("archive_saved") is not saved:
        return False
    hint = row.get("read_archive_hint")
    span = row.get("char_range", [0, 0])
    if hint is not None or strict and saved:
        if (not saved or not isinstance(hint, dict) or hint.get("expected_content_sha256") != digest
                or hint.get("url") != row["url"] or not isinstance(span, list) or len(span) != 2
                or hint.get("offset") != span[0]):
            return False
    cursor = row.get("continue") or {}
    return (cursor.get("reader") != "read_archive"
            or saved and cursor.get("url") == row["url"] and cursor.get("expected_content_sha256") == digest
            and isinstance(span, list) and len(span) == 2 and cursor.get("offset") == span[1])


def inspect_documents(candidates, condition, args, captures, sections, excerpts, pages, archived_urls,
                      *, raw_hashes=None, archive_versions=None):
    """Keep the raw URL spelling for legacy scores. Bind all evidence by product identity."""
    from local_crawler.network import normalize_url

    expected = _indexed(candidates)
    if len(expected) != len(candidates) or any(c.get("label") not in LABELS for c in candidates):
        raise ValueError("invalid label or duplicate candidate")
    if condition not in CONDITIONS:
        raise ValueError("unknown condition")
    strict = raw_hashes is not None
    cap, page = _indexed(captures), _indexed(pages)
    sec, exc = _indexed(sections), _indexed(excerpts)
    archived = {normalize_url(url): url for url in archived_urls}
    errors = Counter()
    errors["offset_sha_errors"] += len((set(cap) | set(page) | set(sec) | set(exc)) - set(expected))
    errors["archive_truthfulness_errors"] += len(set(archived) - (set(page) & set(expected)))
    errors["archive_truthfulness_errors"] += len(archived_urls) - len(archived)
    docs = []
    for key, (candidate,) in expected.items():
        problems = []
        capture = (cap[key] or [{}])[0]
        pg = (page[key] or [{}])[0]
        meta = capture.get("devdocs", {})
        body = capture.get("markdown", "")
        digest = sha256(body.encode()).hexdigest() if body else None
        raw = (raw_hashes or {}).get(key, meta.get("raw_sha256", capture.get("raw_sha256")))
        stamp = meta.get("retrieved_at", capture.get("retrieved_at"))
        saved = key in archived
        hard = candidate.get("hard_constraint_" + condition, candidate.get("hard_constraint", False))
        if type(hard) is not bool:
            raise ValueError("invalid exclusion")
        if hard and (sec[key] or exc[key] or saved):
            problems.append("excluded_document_exposed")
            errors["hard_constraint_leak_errors"] += 1
        if sec[key] and exc[key]:
            problems.append("section_excerpt_overlap")
            errors["section_excerpt_overlap_errors"] += 1
        if saved and archive_versions is not None and archive_versions.get(key) != (digest, raw):
            problems.append("archive_version")
            errors["archive_truthfulness_errors"] += 1
        for row in [*page[key], *sec[key], *exc[key]]:
            if not _archive_matches(row, saved, digest, strict):
                problems.append("archive_claim")
                errors["archive_truthfulness_errors"] += 1

        read = False
        if cap[key] or page[key]:
            read = (len(cap[key]) == len(page[key]) == 1 and bool(body.strip())
                    and pg.get("status") in {"read", "record_read"}
                    and pg.get("total_chars", len(body)) == len(body)
                    and _source_matches(capture, key, digest, raw, stamp, required=False)
                    and _source_matches(meta, key, digest, raw, stamp, required=strict)
                    and _source_matches(pg, key, digest, raw, stamp, required=strict)
                    and pg.get("intent_alignment", {}).get("semantic_truth_verified", False) is False)
            if strict:
                read = (read and pg.get("cached") is False
                        and {"requested_url", "final_url", "total_chars"} <= pg.keys()
                        and type(pg["total_chars"]) is int
                        and pg.get("representation") == meta.get("representation")
                        and (pg["representation"] != "markdown-source" or digest == raw)
                        and datetime.fromisoformat(stamp).tzinfo is not None)
                if (type(pg.get("sections_returned")) is not int or pg["sections_returned"] != len(sec[key])
                        or pg.get("unverified_excerpt_included") is not bool(exc[key])):
                    problems.append("passage_count")
                    errors["offset_sha_errors"] += 1
            if not read:
                problems.append("missing_duplicate_or_invalid_read")
                errors["offset_sha_errors"] += 1
        for field, rows, limit in (("section", sec[key], args.get("max_chars_per_section", 3500)),
                                   ("excerpt", exc[key], 1200)):
            seen = set()
            for row in rows:
                valid = (read and _span_matches(row, body, limit)
                         and row.get("content_sha256") == digest
                         and _source_matches(row, key, digest, raw, stamp, required=strict)
                         and _eligible(row) and _eligible(pg))
                if valid and strict:
                    valid = (row.get("final_url") == pg["final_url"]
                             and row.get("evidence_kind") == pg.get("evidence_kind"))
                    if field == "section":
                        valid = (valid and {"section_char_range", "heading_path"} <= row.keys()
                                 and pg["intent_alignment"].get("eligible") is True
                                 and not pg.get("section_omission_reason")
                                 and row["intent_alignment"].get("level") in {"weak", "medium", "strong"}
                                 and row["intent_alignment"].get("document_level") == pg["intent_alignment"]["level"])
                    else:
                        valid = valid and row.get("semantic_truth_verified") is False
                if valid:
                    span = tuple(row["char_range"])
                    valid = span not in seen
                    seen.add(span)
                if not valid:
                    problems.append("invalid_or_duplicate_" + field)
                    errors["offset_sha_errors"] += 1

        alignment = pg.get("intent_alignment", {})
        doc = {"url": candidate["url"], "normalized_url": key, "label": candidate["label"],
               "hard_constraint": hard, "raw_sha256": raw, "content_sha256": digest,
               "page_status": pg.get("status"), "problems": problems,
               "page_level": alignment.get("level"), "page_reason": alignment.get("reason"),
               "section_levels": [r.get("intent_alignment", {}).get("level") for r in sec[key]]}
        if "decision_alignment" in alignment:
            decision = alignment["decision_alignment"]
            doc["decision"] = {k: decision[k] for k in (
                "choice", "score", "request_direction", "claim_stance",
            ) if k in decision}
        for mode in ("normalized", "legacy_exact"):
            def present(rows):
                return any(mode == "normalized" or r["url"] == candidate["url"] for r in rows)

            doc[mode] = {
                "read": read and present(page[key]),
                "section": not problems and present(sec[key]),
                "unverified_excerpt": not problems and present(exc[key]),
                "archived": saved and (mode == "normalized" or candidate["url"] == archived[key]),
            }
        docs.append(doc)
    return docs, errors


def check_response(query, args, result, documents, fetches):
    """An intentional hold or selection limit is not a failed acquisition."""
    from local_crawler.network import normalize_url

    failures = []
    plan = query_plan(query, args)
    diagnostics = result["intent_diagnostics"]
    limits = result["limits"]
    if not all(isinstance(row.get("status"), str) for row in result["failed_urls"]):
        raise ValueError("missing read failure status")
    if (result.get("query") != query or diagnostics["query_plan"] != plan
            or result["routing"]["sources_requested"] != args.get("sources", ["web"])
            or result["routing"]["language_hint"] != args.get("language")
            or limits.get("max_pages") != args.get("max_pages", 4)
            or limits.get("max_sections") != args.get("max_sections", 6)):
        failures.append("wrong_query_or_condition")
    if (result["status"] not in {"ok", "partial", "records_read", "no_aligned_candidates",
                                 "no_relevant_sections"} or not result["pages"]
            or result["failed_urls"] or result["discovery"]["completeness"] != "complete"):
        failures.append("read_or_discovery_failure")
    if (result["status"] == "ok" and not result["sections"]
            or result["status"] in {"no_aligned_candidates", "no_relevant_sections"} and result["sections"]):
        failures.append("inconsistent_status")
    if set(limits["limits_reached"]) - {"unverified_excerpt_limit", "page_selection_limit"}:
        failures.append("timeout_or_truncation")
    if any(p.get("archive_issue") for p in result["pages"]) or "archive_link_unavailable" in result["warnings"]:
        failures.append("archive_issue")
    if (any(limits.get(k + "_returned") != len(result[k])
            for k in ("pages", "sections", "unverified_excerpts"))
            or any(limits.get(k + "_total") != len(result[k])
                   for k in ("pages", "sections", "failed_urls", "rejected_pages"))
            or limits.get("pages_read") != len(result["pages"])
            or limits.get("candidate_reads") != len(fetches)
            or len(result["sections"]) > args.get("max_sections", 6)
            or len(result["pages"]) > args.get("max_pages", 4)):
        failures.append("delivery_counts")
    handoff = diagnostics["caller_handoff"]
    if (handoff.get("semantic_truth_verified") is not False or handoff.get("verification_required") is not True
            or result.get("semantic_truth_verified", False) is not False
            or diagnostics.get("semantic_truth_verified", False) is not False):
        failures.append("verification_claim")
    counts = handoff["evidence_counts"]
    if (counts.get("unverified_excerpts") != len(result["unverified_excerpts"])
            or counts.get("candidate_metadata") != len(result["candidates"])
            or counts.get("failed_urls") != len(result["failed_urls"])
            or sum(counts[k] for k in ("source_passages", "limited_text", "structured_record",
                                       "metadata_observation", "weak_sections")) != len(result["sections"])):
        failures.append("handoff_counts")
    candidates = _indexed(result["candidates"])
    if set(candidates) != {d["normalized_url"] for d in documents} or any(len(v) != 1 for v in candidates.values()):
        failures.append("candidate_set")
    observed = Counter(map(normalize_url, fetches))
    if observed != Counter(d["normalized_url"] for d in documents if d["normalized"]["read"]):
        failures.append("fetch_set")
    for doc in documents:
        candidate = (candidates.get(doc["normalized_url"]) or [{}])[0]
        doc["read_status"] = candidate.get("read_status")
        doc["selection_reason"] = candidate.get("selection_reason")
        if "decision_score" in candidate.get("intent_alignment", {}):
            doc["candidate_score"] = candidate["intent_alignment"]["decision_score"]
        if (candidate.get("fetched") is not doc["normalized"]["read"]
                or doc["normalized"]["read"] and doc["read_status"] != "captured"):
            failures.append("read_status")
    if any(d["problems"] for d in documents):
        failures.append("document_integrity")
    return list(dict.fromkeys(failures))


def number(value):
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _answer_state(question, answers):
    if not answers:
        return "missing"
    if len(answers) != 1:
        return "duplicate"
    answer, kind = answers[0], question["type"]
    if answer.get("type") == "refusal":
        return "refused"
    if answer.get("type", kind) != kind:
        return "invalid"
    if kind == "choice":
        valid = answer.get("choice") in [c["value"] for c in question["choices"]]
    else:
        value = answer.get("score" if kind == "score" else "probability")
        valid = number(value) and value <= (3 if kind == "score" else 1)
    return "received" if valid else "invalid"


class DecisionObserver:
    """Observe one isolated reranker, never credentials, payload text or exception messages.

    A dispatch is a request started by HTTPX. Product calls count only parsed
    responses. A stage can be skipped without dispatch (cooldown or deadline).
    """

    def __init__(self):
        self.stages = []
        self.attempts = 0
        self.trace = None

    async def _sent(self, _request):
        self.attempts += 1

    def attach(self, reranker):
        call, get_client = reranker._call_decisions, reranker._get_client

        def observed_client():
            client = get_client()
            hooks = client.event_hooks["request"]
            if self._sent not in hooks:
                hooks.append(self._sent)
            return client

        async def observed_call(*, stage, data, questions, trace, deadline):
            self.trace = trace
            before = self.attempts
            previous_tokens = trace.input_tokens
            answers = None
            try:
                answers = await call(stage=stage, data=data, questions=questions, trace=trace, deadline=deadline)
                return answers
            finally:
                self._record(stage, data, questions, answers, self.attempts - before,
                             trace.input_tokens - previous_tokens)

        reranker._get_client = observed_client
        reranker._call_decisions = observed_call

    def _record(self, stage, data, questions, answers, attempts, tokens):
        urls = {str(item["index"]): item["url"]
                for field in ("candidates", "documents", "passages") for item in data.get(field, [])}
        by_name = defaultdict(list)
        for answer in answers or []:
            name = answer.get("name")
            by_name[name if isinstance(name, str) else None].append(answer)
        rows = []
        for question in questions:
            name = question["name"]
            state = _answer_state(question, by_name.pop(name, []))
            if answers is None:
                state = "failed" if attempts else "not_sent"
            rows.append({"name": name, "url": urls.get(name.rsplit("_", 1)[-1]), "state": state})
        self.stages.append({"stage": stage, "attempts": attempts, "response": answers is not None,
                            "input_tokens": tokens,
                            "questions": rows, "unexpected_answers": sum(map(len, by_name.values()))})

    def assess(self, result, model):
        problems = []
        raw = result.get("decision_api")
        if not isinstance(raw, dict):
            problems.append("missing_trace")
            raw = {}
        if self.trace is not None and raw != self.trace.as_dict():
            problems.append("trace_mismatch")
            raw = self.trace.as_dict()
        trace = dict(raw)
        if trace.get("enabled") is not True or trace.get("model") != model:
            problems.append("inactive_or_wrong_model")
        for field in ("calls", "input_tokens", "cached_tokens", "refusals", "latency_ms", "estimated_cost_usd"):
            v = trace.get(field)
            if not number(v) or field not in {"latency_ms", "estimated_cost_usd"} and type(v) is not int:
                problems.append("invalid_trace")
                trace[field] = 0
        reasons = trace.get("fallback_reasons")
        if not isinstance(reasons, list) or not all(isinstance(r, str) and r for r in reasons):
            problems.append("invalid_trace")
            reasons = []
        trace["fallback_reasons"] = list(dict.fromkeys(reasons))
        if reasons:
            problems.append("fallback")
        if trace["refusals"]:
            problems.append("refusal")
        if (trace["calls"] and (not trace["input_tokens"] or not trace["estimated_cost_usd"])
                or any(s["response"] and not s["input_tokens"] for s in self.stages)):
            problems.append("cost_unknown")
        if (trace["calls"] != sum(s["response"] for s in self.stages)
                or trace.get("used") is not bool(trace["calls"])
                or trace["cached_tokens"] > trace["input_tokens"]):
            problems.append("inconsistent_trace")

        questions = [q for stage in self.stages for q in stage["questions"]]
        states = Counter(q["state"] for q in questions)
        if any(s["unexpected_answers"] for s in self.stages):
            problems.append("unexpected_answers")
        if states["missing"] or states["invalid"] or states["duplicate"]:
            problems.append("incomplete_answers")
        if states["refused"] != trace["refusals"]:
            problems.append("refusal_count")
        if states["failed"] or states["not_sent"]:
            problems.append("decision_not_reached")
        stages = {s["stage"]: s for s in self.stages}
        expected = set(result.get("expected_stages", ()))
        if (expected - stages.keys()
                or not self.stages and result.get("expected_stages") != []):
            problems.append("decision_not_reached")
        if (len(stages) != len(self.stages) or not stages.keys() <= set(STAGES)
                or trace.get("stages") != [s["stage"] for s in self.stages if s["response"]]
                or any(s["response"] and s["attempts"] != 1 for s in self.stages)):
            problems.append("inconsistent_stages")
        stage_status = {}
        for name in STAGES:
            s = stages.get(name)
            if not s:
                stage_status[name] = "not_reached" if name in expected else "not_requested"
            elif not s["attempts"]:
                stage_status[name] = "not_sent"
            elif not s["response"]:
                stage_status[name] = "failed"
            elif any(q["state"] != "received" for q in s["questions"]):
                stage_status[name] = "incomplete"
            else:
                stage_status[name] = "received"
        mode = ("fallback" if reasons else "refused" if trace["refusals"]
                else "not_reached" if not trace["calls"] and problems
                else "api_error" if problems else "model" if questions else "not_requested")
        return {
            "mode": mode, "problems": list(dict.fromkeys(problems)), "stages": self.stages,
            "stage_status": stage_status,
            "question_counts": dict(states), "dispatches": self.attempts,
            "failed_dispatches": sum(s["attempts"] for s in self.stages if not s["response"]),
            "skipped_stages": sum(not s["attempts"] for s in self.stages),
            "fallback_events": len(self.trace.fallback_reasons) if self.trace is not None else None,
            "trace": trace,
        }
