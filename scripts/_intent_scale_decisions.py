"""Per-case observations for scale runs, independent of the product's decision trace.

Freeze eligible targets before the reranker can filter or reorder them. Observe the
HTTP request and only the bounded body bytes consumed by the product. Retain no
credentials, payload text, free-form responses or exception messages.
"""
from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from hashlib import sha256
import json

if __package__:
    from . import _decision_inputs as inputs
else:
    import _decision_inputs as inputs

STAGES = ("stage1_candidates", "stage2_documents", "stage3_sections")
_FIELDS = dict(zip(STAGES, ("candidates", "documents", "passages")))
_TYPES = {"cand": "score", "doc_choice": "choice", "doc_score": "score",
          "doc_stance": "choice", "req_dir": "choice", "sec": "predicate"}


def _valid_number(value, limit):
    return inputs.projected_number(value, limit) is not None


def _answer(question, items):
    """A duplicate never wins, but an explicit veto or refusal remains observable."""
    if not items:
        return {"state": "missing"}
    kind = question["type"]
    if len(items) != 1:
        return {"state": "duplicate", "refused": any(x.get("type") == "refusal" for x in items),
                "veto": kind == "predicate" and any(_answer(question, [x]).get("value") == 0 for x in items)}
    row = items[0]
    if row.get("type") == "refusal":
        return {"state": "refused", "refused": True}
    confidence = row.get("confidence")
    invalid = {"state": "invalid"}
    if (row.get("type") != kind or (kind != "predicate" or "confidence" in row)
            and not _valid_number(confidence, 1)):
        return invalid
    if kind == "choice":
        value = row.get("choice")
        if not inputs.approved_answer(row):
            return invalid
        allowed = {v["value"] for v in question.get("choices", [])
                   if isinstance(v, dict) and isinstance(v.get("value"), str)}
        probs = row.get("probabilities", [])
        if not isinstance(value, str) or value not in allowed or not isinstance(probs, list):
            return invalid
        total = 0
        for p in probs:
            if (not isinstance(p, dict) or not isinstance(p.get("value"), str)
                    or p["value"] not in allowed or not _valid_number(p.get("probability"), 1)):
                return invalid
            allowed.remove(p["value"])
            total += p["probability"]
        if total > 1.000001:
            return invalid
    else:
        value = row.get("probability" if kind == "predicate" else "score")
        if not _valid_number(value, 1 if kind == "predicate" else 3):
            return invalid
    return {"state": "received", "value": value, "confidence": confidence}


def _usage(body, dispatched):
    """Do not infer billing from HTTP status or from the presence of an answer list."""
    if not dispatched:
        return 0, 0, None
    if body is None or dispatched != 1:
        return 0, 0, "usage_unavailable"
    usage = body.get("usage")
    if not isinstance(usage, dict) or "input_tokens" not in usage:
        return 0, 0, "missing_input_tokens"
    total = usage["input_tokens"]
    if type(total) is not int or not 0 < total <= 1_000_000_000:
        return 0, 0, "invalid_input_tokens"
    details = usage.get("input_tokens_details", {})
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else None
    if type(cached) is not int or not 0 <= cached <= total:
        return total, 0, "invalid_cached_tokens"
    return total, cached, None


def _estimated_cost(tokens, cached):
    from local_crawler.decision_rerank import INPUT_USD_PER_M, CACHED_INPUT_USD_PER_M

    return round(((tokens - cached) * INPUT_USD_PER_M + cached * CACHED_INPUT_USD_PER_M) / 1e6, 8)


def _body_answers(body):
    if body is not None:
        for field in ("answers", "output", "decisions"):
            if isinstance(body.get(field), list):
                return body[field]
    return None


def _target(item, index, stage, sources):
    target = {"index": index, "url": item["url"]}
    if stage == STAGES[1]:
        source = sources[item["url"]]
        target.update(content_sha256=source.content_sha256, raw_sha256=source.raw_sha256)
    elif stage == STAGES[2]:
        target.update(char_range=list(item["char_range"]), content_sha256=item["content_sha256"])
    return target


def _expected_epub_merge(service, page, source):
    """Freeze the prior and incoming chapter windows before either can be replaced."""
    from local_crawler.documents import indexed_blocks

    prior = service.archive.get_stored(page["url"], 10**12)
    total = page["chapter_count"]

    def blocks(version):
        if version["engine"] != "epub" or version["chapter_count"] != total:
            raise ValueError("unrelated edition")
        text, index = version["markdown"], version["chapter_index"]
        parts = {k: text[slice(*span)] for k, span in index.items()}
        if indexed_blocks(parts, total, kind="Chapter") != (text, index):
            raise ValueError("inconsistent chapter index")
        return parts

    if (not prior or prior["url"] != page["url"] or not source.raw_sha256
            or prior["original"]["sha256"] != source.raw_sha256
            or sha256(prior["markdown"].encode()).hexdigest() != prior["extraction_revision_sha256"]):
        return None
    merged, _ = indexed_blocks(blocks(prior) | blocks(page), total, kind="Chapter")
    return sha256(merged.encode()).hexdigest()


def _reopen_merge(service, url, source, expected):
    """Authorize the independently predicted extraction, never a section's own text."""
    page = service.archive.get_stored(url, 10**12)
    if (not page or page["url"] != url or page["engine"] != "epub"
            or page["devdocs"]["raw_sha256"] != source.raw_sha256
            or page["original"]["sha256"] != source.raw_sha256
            or sha256(service.originals.read(page["original"])).hexdigest() != source.raw_sha256
            or page["devdocs"]["content_sha256"] != expected
            or page["extraction_revision_sha256"] != expected
            or sha256(page["markdown"].encode()).hexdigest() != expected):
        return None
    reopened = service.read_archive(url=url, expected_content_sha256=expected, max_chars=100)
    if (reopened["url"] == url and reopened["content_sha256"] == expected
            and reopened["markdown"] == page["markdown"][:100]):
        return inputs.Source(page["markdown"], expected, source.raw_sha256)
    return None


def verified_revision(revision, previous_digest, current_digest, raw):
    return bool(revision and revision.get("verified") is True and raw and previous_digest
                and revision.get("raw_sha256") == raw
                and revision.get("document_sha256") == previous_digest != current_digest
                and revision.get("passage_sha256") == current_digest)


class DecisionObserver:
    def __init__(self):
        self.stages = []
        self.problems = []
        self.trace = None
        self.targets = {}
        self.planned = {}
        self.sources = {}
        self.inputs = {}
        self.omitted_passages = []
        self.revisions = {}
        self.attempts = 0
        self.on_usage = None

    def _plan(self, stage, items, plan):
        if stage in self.targets:
            self.problems.append("duplicate_plan")
        expected = inputs.prepare(_FIELDS[stage], items, plan, self.sources)
        self.inputs[stage] = expected
        self.problems.extend(expected.problems)
        targets = [_target(item, i, stage, self.sources) for i, item in enumerate(items[:expected.count])]
        self.targets[stage] = targets
        if stage == STAGES[2] and expected.omitted:
            self.omitted_passages = [_target(items[i], i, stage, self.sources)
                                     for i in range(expected.count, len(items))]
        self.planned[stage] = {name: None if i is None else targets[i]
                               for name, i in expected.questions().items()}

    def attach(self, reranker, *, service=None):
        from local_crawler import decision_rerank as dr

        candidates = reranker.score_candidates
        documents = reranker.evaluate_documents
        sections = reranker.rerank_sections
        get_client = reranker._get_client
        call = reranker._call_decisions
        expected_merges = {}

        async def before_candidates(rows, plan, **kw):
            self._plan(STAGES[0], rows[:dr.MAX_CANDIDATES], plan)
            return await candidates(rows, plan, **kw)

        async def before_documents(pages, alignments, plan, **kw):
            eligible, self.sources = inputs.documents(pages, alignments)
            # Ordinary Markdown, HTML and JSON fixtures cannot merge. PDF
            # extractions are held before this stage. Only indexed EPUB reads
            # may legitimately expand from the same archived bytes.
            for page in pages:
                if service and page.get("engine") == "epub" and page.get("chapter_index"):
                    url = page["url"]
                    try:
                        expected_merges[url] = await asyncio.to_thread(
                            _expected_epub_merge, service, page, self.sources[url])
                    except Exception:
                        expected_merges[url] = None
            self._plan(STAGES[1], eligible, plan)
            return await documents(pages, alignments, plan, **kw)

        async def before_sections(rows, plan, **kw):
            for row in rows[:dr.MAX_SECTIONS]:
                url, current = row["url"], row["content_sha256"]
                source = self.sources.get(url)
                if not source or current == source.content_sha256 or url in self.revisions:
                    continue
                verified = None
                if current and expected_merges.get(url) == current:
                    try:
                        verified = await asyncio.to_thread(_reopen_merge, service, url, source, current)
                    except Exception:
                        pass  # The new version remains unverified.
                self.revisions[url] = {
                    "document_sha256": source.content_sha256, "passage_sha256": current,
                    "raw_sha256": source.raw_sha256, "verified": verified is not None,
                }
                if verified:
                    self.sources[url] = verified
                else:
                    self.problems.append("merged_source_unverified")
            self._plan(STAGES[2], rows[:dr.MAX_SECTIONS], plan)
            self.sources.clear()
            return await sections(rows, plan, **kw)

        def observed_client():
            client = get_client()
            for name, hook in (("request", self._sent), ("response", self._response)):
                if hook not in client.event_hooks[name]:
                    client.event_hooks[name].append(hook)
            return client

        async def observed_call(*, stage, data, questions, trace, deadline):
            self.trace = trace
            self.sent = self.body = self.status = None
            before = self.attempts
            answers = None
            try:
                answers = await call(stage=stage, data=data, questions=questions, trace=trace, deadline=deadline)
                return inputs.guard_choices(answers)
            finally:
                self._record(stage, data, questions, answers, self.attempts - before)
                self.sent = self.body = None

        reranker.score_candidates = before_candidates
        reranker.evaluate_documents = before_documents
        reranker.rerank_sections = before_sections
        reranker._get_client = observed_client
        reranker._call_decisions = observed_call

    async def _sent(self, request):
        self.attempts += 1
        self.sent = json.loads(request.content)

    async def _response(self, response):
        # Preserve streaming, size checks and cancellation. Never consume an
        # untrusted body that the client itself declined to read.
        from local_crawler.decision_rerank import MAX_RESPONSE_JSON_BYTES

        self.status = response.status_code
        original = response.aiter_bytes

        async def observe(*args, **kw):
            buf = bytearray()
            async for chunk in original(*args, **kw):
                if len(buf) + len(chunk) <= MAX_RESPONSE_JSON_BYTES:
                    buf.extend(chunk)
                yield chunk
            self.body = bytes(buf)

        response.aiter_bytes = observe

    def _record(self, stage, data, questions, answers, attempts):
        targets = self.targets.get(stage, [])
        plan = self.planned.get(stage, {})
        expected = self.inputs.get(stage)
        input_issues = []
        if self.sent is not None:
            actual = inputs.wire_data(self.sent)
            input_issues = expected.check(actual) if expected else ["unplanned_decision_input"]
            if expected and not expected.matches_questions(self.sent["questions"]):
                input_issues.append("wrong_decision_questions")
            if (actual != data or self.sent["questions"] != questions
                    or self.sent.get("model") != self.trace.model):
                input_issues.append("request_changed")
            data, questions = actual, self.sent["questions"]
        rows = data.get(_FIELDS[stage], [])
        if (not isinstance(rows, list) or len(rows) != len(targets) or any(
                not isinstance(item, dict) or item.get("index") != target["index"]
                or item.get("url") != target["url"][:500]
                or item.get("char_range") != target.get("char_range")
                for item, target in zip(rows, targets))):
            input_issues.append("wrong_decision_targets")
        declared = Counter((q["name"], q["type"]) for q in questions)
        if declared != Counter((k, _TYPES[k.rstrip("_0123456789")]) for k in plan):
            input_issues.append("wrong_decision_questions")
        self.problems.extend(input_issues)

        body = None
        if self.body:
            try:
                value = json.loads(self.body)
                if isinstance(value, dict):
                    body = value
                    if "model" in body and body["model"] != self.trace.model:
                        self.problems.append("wrong_response_model")
            except (ValueError, RecursionError):
                pass
        tokens, cached, usage_issue = _usage(body, attempts)
        if self.on_usage is not None:
            self.on_usage(_estimated_cost(tokens, cached), usage_issue)
        raw = _body_answers(body)
        indexed = defaultdict(list)
        issues = Counter()
        if answers is not None:
            if raw is None or answers != [a for a in raw if isinstance(a, dict)]:
                self.problems.append("altered_wire_answers")
            for item in raw or []:
                if not isinstance(item, dict):
                    issues["invalid"] += 1
                elif isinstance(item.get("name"), str) and item["name"] in plan:
                    indexed[item["name"]].append(item)
                else:
                    issues["unexpected"] += 1
        observed = []
        for q in questions:
            name = q["name"]
            target = plan.get(name)
            if target is None and name != "req_dir":
                continue  # Unexpected question, retain no arbitrary identifiers.
            outcome = (_answer(q, indexed[name]) if answers is not None
                       else {"state": "failed" if attempts else "not_sent"})
            if outcome["state"] in {"missing", "duplicate", "invalid"}:
                issues[outcome["state"]] += 1
            observed.append({"name": name, "url": None, **(target or {}), **outcome})
        self.stages.append({
            "stage": stage, "attempts": attempts, "http_status": self.status, "response": answers is not None,
            "input_verified": not input_issues if self.sent is not None else None,
            "omitted_by_byte_limit": expected.omitted if expected else None,
            "sent_questions": len(questions) if attempts else 0,
            "input_tokens": tokens, "cached_tokens": cached, "usage_issue": usage_issue,
            "questions": observed, "answer_issues": dict(issues), "unexpected_answers": issues["unexpected"],
        })

    def assess(self, result, model):
        self.sources.clear()
        problems = list(self.problems)
        if "query" in result and any(p.query_sha != inputs.digest(result["query"]) for p in self.inputs.values()):
            problems.append("wrong_decision_query")
        returned = result.get("decision_api")
        if not isinstance(returned, dict):
            problems.append("missing_trace")
            returned = {}
        trace = self.trace.as_dict() if self.trace is not None else returned
        if trace != returned:
            problems.append("trace_mismatch")
        if trace.get("enabled") is not True or trace.get("model") != model:
            problems.append("inactive_or_wrong_model")
        accepted = [s["stage"] for s in self.stages if s["response"]]
        questions = [q for s in self.stages for q in s["questions"]]
        states = Counter(q["state"] for q in questions)
        answer_issues = {s["stage"]: s["answer_issues"] for s in self.stages if s["answer_issues"]}
        refusals = sum(bool(q.get("refused")) for q in questions)
        tokens = sum(s["input_tokens"] for s in self.stages)
        cached = sum(s["cached_tokens"] for s in self.stages)
        known_cost = _estimated_cost(tokens, cached)
        usage_issues = {s["stage"]: s["usage_issue"] for s in self.stages if s["usage_issue"]}
        if trace.get("calls") and not self.attempts:
            usage_issues["unobserved"] = "unobserved_calls"
        if (trace.get("calls") != len(accepted) or trace.get("used") is not bool(accepted)
                or trace.get("stages") != accepted or trace.get("refusals") != refusals
                or trace.get("answer_issues", {}) != answer_issues):
            problems.append("inconsistent_trace")
        latency = trace.get("latency_ms", 0)
        if not _valid_number(latency, 1e12):
            problems.append("invalid_trace")
            latency = 0
        cost = trace.get("estimated_cost_usd")
        if (trace.get("input_tokens", 0) != tokens or trace.get("cached_tokens", 0) != cached
                or not _valid_number(cost, 1e9) or abs(cost - known_cost) > .000000501
                or trace.get("usage_issues", {}) != usage_issues
                or trace.get("estimated_cost_incomplete", False) is not bool(usage_issues)):
            problems.append("usage_mismatch")
        if usage_issues:
            problems.append("cost_unknown")
        reasons = trace.get("fallback_reasons", [])
        if not isinstance(reasons, list) or not all(isinstance(r, str) and r for r in reasons):
            problems.append("invalid_trace")
            reasons = []
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            problems.append("fallback")
        if refusals:
            problems.append("refusal")
        if answer_issues:
            problems.append("incomplete_answers")
        if any(s["unexpected_answers"] for s in self.stages):
            problems.append("unexpected_answers")

        stages = {s["stage"]: s for s in self.stages}
        expected = [stage for stage in STAGES if self.planned.get(stage)]
        if (states["failed"] or states["not_sent"] or set(expected) - stages.keys()
                or result.get("documents") and STAGES[1] not in self.planned):
            problems.append("decision_not_reached")
        if (len(stages) != len(self.stages) or not stages.keys() <= set(expected)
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
            elif (s["input_verified"] is False or s["answer_issues"]
                  or s["sent_questions"] != len(self.planned.get(name, {}))
                  or any(q["state"] != "received" for q in s["questions"])):
                stage_status[name] = "incomplete"
            else:
                stage_status[name] = "received"
        mode = ("fallback" if reasons else "refused" if refusals
                else "not_reached" if not accepted and problems
                else "api_error" if problems else "model" if questions else "not_requested")
        return {
            "mode": mode, "problems": list(dict.fromkeys(problems)), "stages": self.stages,
            "stage_status": stage_status, "planned_questions": self.planned,
            "revisions": self.revisions,
            "passages_omitted_by_byte_limit": self.omitted_passages,
            "expected_stages": expected, "answer_issues": answer_issues, "usage_issues": usage_issues,
            "estimated_cost_incomplete": bool(usage_issues), "known_estimated_cost_usd": known_cost,
            "question_counts": dict(states), "dispatches": self.attempts,
            "failed_dispatches": sum(s["attempts"] for s in self.stages if not s["response"]),
            "skipped_stages": sum(not s["attempts"] for s in self.stages),
            "fallback_events": len(self.trace.fallback_reasons) if self.trace is not None else None,
            "trace": {"calls": len(accepted), "input_tokens": tokens, "cached_tokens": cached,
                      "latency_ms": latency, "estimated_cost_usd": round(known_cost, 6),
                      "refusals": refusals, "fallback_reasons": reasons},
        }


def _projected_number(actual, value, *, keep_nonzero=False):
    rounded = round(value, 4)
    return type(actual) in (int, float) and actual == (value if keep_nonzero and not rounded else rounded)


def check_projections(documents, usage):
    """Compare delivered values, not just field presence. Filtered passages can be absent."""
    problems = usage["problems"]
    by_url = defaultdict(list)
    for stage in usage["stages"]:
        for q in stage["questions"]:
            by_url[q["url"]].append(q)
    direction = next((q for q in by_url[None] if q["state"] == "received"), None)
    clipped = {(p["url"], p["content_sha256"], tuple(p["char_range"]))
               for p in usage.get("passages_omitted_by_byte_limit", [])}
    for doc in documents:
        url = doc["normalized_url"]
        asked = by_url[url]
        doc["model_questions"] = {q["name"]: q["state"] for q in asked}
        current = doc.get("returned_content_sha256", doc["content_sha256"])
        previous = doc.get("previous_decision", {})
        for projection in (previous, doc.get("decision", {})):
            for field in (*inputs.CHOICE_VALUES, *inputs.DECISION_LIMITS):
                if field in projection and projection[field] is None:
                    problems.append("invalid_" + field)
        revision = usage.get("revisions", {}).get(url)
        original = revision["document_sha256"] if revision else previous.get("content_sha256", current)
        if previous or revision:
            if (not verified_revision(revision, original, current, doc["raw_sha256"])
                    and "merged_source_unverified" not in problems):
                problems.append("merged_source_unverified")
            if ("decision" in doc or previous and (doc.get("decision_unassessed") is not True
                    or original == current or previous.get("content_sha256") != original)):
                problems.append("stale_document_decision")
        if any(("content_sha256" in q and q["content_sha256"] != (current if "char_range" in q else original))
               or q.get("raw_sha256", doc["raw_sha256"]) != doc["raw_sha256"] for q in asked):
            problems.append("wrong_decision_version")
        valid = {q["name"].rsplit("_", 1)[0]: q for q in asked if q["state"] == "received"}
        candidate = valid.get("cand")
        for field in ("candidate_score", "candidate_confidence"):
            if field in doc and doc[field] is None:
                problems.append("invalid_" + field)
        if candidate is not None:
            if "candidate_score" not in doc:
                problems.append("missing_candidate_score")
            elif (not _projected_number(doc["candidate_score"], candidate["value"])
                  or not _projected_number(doc.get("candidate_confidence"), candidate["confidence"],
                                           keep_nonzero=True)):
                problems.append("changed_candidate_score")
        elif "candidate_score" in doc:
            problems.append("unexpected_candidate_score")
        decision = previous or doc.get("decision", {})
        choice, score = valid.get("doc_choice"), valid.get("doc_score")
        if choice and score:
            if not {"choice", "score"} <= decision.keys():
                problems.append("missing_document_decision")
            elif (choice["value"] != decision["choice"]
                  or not _projected_number(decision["score"], score["value"])
                  or not _projected_number(decision.get("choice_confidence"), choice["confidence"])
                  or not _projected_number(decision.get("score_confidence"), score["confidence"],
                                           keep_nonzero=True)):
                problems.append("changed_document_decision")
            for key, question in (("request_direction", direction), ("claim_stance", valid.get("doc_stance"))):
                if question and key not in decision:
                    problems.append("missing_" + key)
                elif not question and key in decision:
                    problems.append("unexpected_" + key)
                elif question and (decision[key] != question["value"] or not _projected_number(
                        decision.get(key + "_confidence"), question["confidence"])):
                    problems.append("changed_" + key)
        elif decision:
            problems.append("unexpected_document_decision")

        passages = {tuple(q["char_range"]): q for q in asked if "char_range" in q}
        for row in doc["section_decisions"]:
            q = passages.get(tuple(row["char_range"]))
            probability = row["decision_probability"]
            if row.get("invalid_probability"):
                problems.append("invalid_section_probability")
            if q and (q.get("veto") or q.get("value") == 0):
                problems.append("section_veto_ignored")
            elif q and q["state"] == "received":
                if not _projected_number(probability, q["value"], keep_nonzero=True):
                    problems.append("changed_section_probability")
            elif probability is not None or row.get("invalid_probability"):
                problems.append("unexpected_section_probability")
            elif not q and (url, current, tuple(row["char_range"])) not in clipped:
                problems.append("unplanned_section")
        if doc["normalized"]["unverified_excerpt"] and any(
            q.get("veto") or q.get("value") == 0 for q in passages.values()
        ):
            problems.append("section_veto_ignored")
