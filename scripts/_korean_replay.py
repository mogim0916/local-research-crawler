"""Shared fixture replay, accounting and fail-closed CLI for both Korean scorers."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextvars import ContextVar
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from local_crawler.config import Settings
from local_crawler.decision_rerank import (
    CACHED_INPUT_USD_PER_M, INPUT_USD_PER_M, MAX_RESPONSE_JSON_BYTES, MAX_SECTIONS,
)
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult

if __package__:
    from . import _decision_inputs as inputs
    from . import _korean_audit as audit
    from . import _korean_grounding as g
else:
    import _decision_inputs as inputs
    import _korean_audit as audit
    import _korean_grounding as g


CAPS = (500, 3500)
MIME = "text/html; charset=utf-8"


class FixtureFetcher:
    def __init__(self):
        self.calls = []
        self.case = {}

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url != self.case["url"]:
            raise ValueError("unexpected fixture URL")
        return FetchResult(url, self.case["html"].encode(), MIME, 200)

    async def aclose(self):
        pass


_DOC = "stage2_documents"
_SEC = "stage3_sections"
_FIELDS = {"doc_choice_0": "choice", "doc_score_0": "score", "req_dir": "request_direction",
           "doc_stance_0": "claim_stance"}
_PROJECTED = {"doc_choice_0": "document", "req_dir": "direction", "doc_stance_0": "stance"}
_CHOICES = inputs.CHOICE_VALUES
_SECTION_NAMES = {f"sec_{i}" for i in range(MAX_SECTIONS)}
_CLI_REPORT = ContextVar("korean_replay", default=None)


def _cost(tokens, cached):
    # The trace rounds each case to six decimals. Meter before rounding for
    # budget decisions, including small requests and partially completed cases.
    return round(((tokens - cached) * INPUT_USD_PER_M + cached * CACHED_INPUT_USD_PER_M) / 1e6, 8)


def _number(value, maximum=1):
    return inputs.projected_number(value, maximum) is not None


def _valid(name, answer):
    """Check the unrounded answer independently of the product projection."""
    if name in _SECTION_NAMES:
        return (answer.get("type") == "predicate" and _number(answer.get("probability"))
                and _number(answer.get("confidence", 0)))
    if not _number(answer.get("confidence")):
        return False
    if name == "doc_score_0":
        return answer.get("type") == "score" and _number(answer.get("score"), 3)
    choices = _CHOICES[_FIELDS[name]]
    if (answer.get("type") != "choice" or not isinstance(answer.get("choice"), str)
            or answer["choice"] not in choices):
        return False
    scores = answer.get("probabilities", [])
    return (isinstance(scores, list)
            and all(isinstance(s, dict) and isinstance(s.get("value"), str)
                    and s["value"] in choices and _number(s.get("probability")) for s in scores)
            and len(scores) == len({s["value"] for s in scores})
            and sum(s["probability"] for s in scores) <= 1.000001)


def _observe(receipt, data):
    """Keep only counts and validated, bounded answer values. Never keep the body."""
    try:
        body = json.loads(data)
    except (ValueError, RecursionError):
        return
    if not isinstance(body, dict):
        return
    if "model" in body and (not isinstance(body["model"], str)
                            or inputs.digest(body["model"]) != receipt["model_sha256"]):
        receipt["input_issues"].append("wrong_response_model")
    usage = body.get("usage")
    tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    if type(tokens) is int and 0 < tokens <= 1_000_000_000:
        details = usage.get("input_tokens_details", {})
        cached = details.get("cached_tokens", 0) if isinstance(details, dict) else None
        valid = type(cached) is int and 0 <= cached <= tokens
        receipt.update(input_tokens=tokens, cached_tokens=cached if valid else 0,
                       usage_issue=None if valid else "invalid_cached_tokens")
    else:
        receipt["usage_issue"] = "missing_input_tokens" if tokens is None else "invalid_input_tokens"
    answers = next((body[k] for k in ("answers", "output", "decisions")
                    if isinstance(body.get(k), list)), None)
    if answers is None:
        return
    receipt["parsed"] = True
    grouped = {key: [] for key in receipt["questions"]}
    for answer in answers:
        name = answer.get("name") if isinstance(answer, dict) else None
        if isinstance(name, str) and name in grouped:
            grouped[name].append(answer)
        else:
            receipt["unexpected_answers"] += 1
    for name, group in grouped.items():
        refused = any(a.get("type") == "refusal" for a in group)
        receipt["refusals"] += int(refused)
        # A duplicate has no score, but a valid explicit veto in it survives.
        if name in _SECTION_NAMES and any(_valid(name, a) and a["probability"] == 0 for a in group):
            receipt.setdefault("vetoes", []).append(name)
        if len(group) != 1:
            status = "duplicate" if group else "missing"
        elif refused:
            status = "refusal"
        elif not _valid(name, group[0]):
            status = "invalid"
        else:
            status = "valid"
            key = "probability" if name in _SECTION_NAMES else group[0]["type"]
            receipt["values"][name] = group[0][key]
            if name in _FIELDS:
                receipt["confidences"][name] = group[0]["confidence"]
        receipt["questions"][name] = status


class _MeterStream(httpx.AsyncByteStream):
    """Tee only bytes already consumed by the client. Preserve its size and time limits."""
    def __init__(self, stream, receipt):
        self.stream, self.receipt = stream, receipt

    async def __aiter__(self):
        data = bytearray()
        for_audit = True
        async for chunk in self.stream:
            if for_audit and len(data) + len(chunk) <= MAX_RESPONSE_JSON_BYTES:
                data.extend(chunk)
            else:
                for_audit = False
            yield chunk
        if for_audit:
            _observe(self.receipt, data)

    async def aclose(self):
        await self.stream.aclose()


class QuestionMeter(httpx.AsyncHTTPTransport):
    """Per-service receipts survive loss of the enclosing research response."""
    def __init__(self):
        super().__init__(trust_env=False)
        self.begin_case()

    def begin_case(self, case=None):
        self.questions = []
        self.receipts = []
        self.plans = {}
        self.sources = {}
        self.input_issues = []
        self.revision = None
        if case:
            self.query_sha = inputs.digest(case["query"])
            self.raw_sha = g.digest(case["html"])
            self.exclude = tuple(dict.fromkeys(s.strip() for s in case.get("exclude_terms") or ()))

    def attach(self, reranker, model):
        """Observe each instance before construction of questions and previews."""
        documents = reranker.evaluate_documents
        sections = reranker.rerank_sections
        call = reranker._call_decisions
        self.model_sha = inputs.digest(model)

        async def checked_call(**kwargs):
            return inputs.guard_choices(await call(**kwargs))

        async def before_documents(pages, alignments, plan, **kwargs):
            eligible, self.sources = inputs.documents(pages, alignments)
            if len(self.sources) != 1 or next(iter(self.sources.values())).raw_sha256 != self.raw_sha:
                self.input_issues.append("wrong_decision_version")
            if plan.exclude_terms != self.exclude:
                self.input_issues.append("wrong_decision_query")
            self.plans[_DOC] = inputs.prepare("documents", eligible, plan, self.sources)
            return await documents(pages, alignments, plan, **kwargs)

        async def before_sections(rows, plan, **kwargs):
            for row in rows[:MAX_SECTIONS]:
                source = self.sources.get(row["url"])
                if source and row["content_sha256"] != source.content_sha256:
                    # No archive exists in this fixed HTML replay. Never
                    # reconstruct the missing source from the proposed quote.
                    self.revision = dict(document_sha256=source.content_sha256,
                                         passage_sha256=row["content_sha256"], verified=False)
                    self.input_issues.append("merged_source_unverified")
            self.plans[_SEC] = inputs.prepare("passages", rows[:MAX_SECTIONS], plan, self.sources)
            return await sections(rows, plan, **kwargs)

        reranker.evaluate_documents = before_documents
        reranker.rerank_sections = before_sections
        reranker._call_decisions = checked_call

    async def handle_async_request(self, request):
        payload = json.loads(request.content)
        questions = payload["questions"]
        names = {q["name"] for q in questions}
        sections = bool(names & _SECTION_NAMES)
        expected = _SECTION_NAMES if sections else _FIELDS.keys()
        stage = _SEC if sections else _DOC
        receipt = dict(stage=stage, parsed=False, unexpected_answers=0, input_issues=[],
                       model_sha256=inputs.digest(payload.get("model")), confidences={},
                       questions=dict.fromkeys(sorted(names & expected), "unanswered"),
                       values={}, refusals=0, usage_issue="usage_unavailable")
        planned = self.plans.get(stage)
        actual = inputs.wire_data(payload)
        if planned:
            receipt["input_issues"].extend(planned.check(actual))
            receipt["omitted_by_byte_limit"] = planned.omitted
            if not planned.matches_questions(questions):
                receipt["invalid_questions"] = True
                receipt["input_issues"].append("wrong_decision_questions")
            if receipt["model_sha256"] != self.model_sha:
                receipt["input_issues"].append("wrong_decision_model")
        else:
            receipt["input_issues"].append("unplanned_decision_input")
        if (len(questions) != len(receipt["questions"]) or not names or any(
                q.get("type") != ("predicate" if sections else "score" if q["name"] == "doc_score_0" else "choice")
                for q in questions) or not sections and
                (not {"doc_choice_0", "doc_score_0"} <= names
                 or ("req_dir" in names) != ("doc_stance_0" in names))):
            receipt["invalid_questions"] = True
        if sections:
            # Include offsets, never previews or URLs. This replay has one
            # document per case. A removed passage with probability 0 is valid.
            passages = actual.get("passages")
            receipt["ranges"] = {
                f"sec_{p['index']}": p["char_range"] for p in passages if isinstance(p, dict)
                and type(p.get("index")) is int and 0 <= p["index"] < MAX_SECTIONS
                and isinstance(p.get("char_range"), list) and len(p["char_range"]) == 2
                and all(type(n) is int for n in p["char_range"])
            } if isinstance(passages, list) else {}
            if names != receipt["ranges"].keys():
                receipt["invalid_questions"] = True
        self.questions.append(names.intersection(_PROJECTED))
        self.receipts.append(receipt)
        response = await super().handle_async_request(request)
        receipt["http_status"] = response.status_code
        if response.is_success and response.headers.get("content-encoding", "identity").strip().lower() == "identity":
            if response.is_stream_consumed:  # Buffered local HTTPX transports.
                if len(response.content) <= MAX_RESPONSE_JSON_BYTES:
                    _observe(receipt, response.content)
            else:
                response.stream = _MeterStream(response.stream, receipt)
        return response


def attach(row, case, result, body, cap, *, rubric_path=None):
    checked = audit.inspect(case, result, body, cap, rubric_path=rubric_path)
    if checked["problems"] and "ok" in row:
        row = row | {"legacy_ok": row["ok"], "ok": False}
    return row | {"audit": checked, "execution": "invalid" if checked["problems"] else "ok"}


def guarded(rows):
    """Keep the original denominator. Unscorable cases never count as successes."""
    keys = [(r["id"], r.get("cap")) for r in rows if "id" in r]
    if not rows or len(keys) != len(set(keys)):
        raise ValueError("empty or duplicate case/cap")
    for row in rows:
        if row.get("execution", "ok") == "ok":
            yield row
        else:
            yield {k: v for k, v in row.items() if k != "stance_ok"} | {
                "ok": False, "matched": False, "withheld": False, "weak_sections": 0,
                "source_passages": 0, "next_action": "unscored", "hold_reason": None,
                "section_hits": row.get("section_hits", []), "excerpt_hits": row.get("excerpt_hits", []),
                "wrong_promoted_strong": False, "wrong_promoted_with_context": False,
            }


def _validate(groups, *, rubric_path=None):
    seen = set()
    if not groups or not all(groups.values()):
        raise ValueError("empty_fixture")
    for cases in groups.values():
        for case in cases:
            key = case["id"]
            if not isinstance(key, str) or not key.strip() or key in seen:
                raise ValueError("empty_or_duplicate_id")
            seen.add(key)
            url = urlsplit(case["url"])
            if not (url.hostname or "").endswith(".test") or url.scheme not in {"http", "https"}:
                raise ValueError("invalid_fixture_url")
            if not case["query"].strip() or not case["html"].strip():
                raise ValueError("empty_input")
            terms = case["forbidden"] if case["expected"] == "hold" else case["must_include"]
            if not isinstance(terms, list) or not terms or not all(t.strip() for t in terms):
                raise ValueError("empty_labels")
            g.target(case, rubric_path=rubric_path)


def _saved(path: Path, report, expected):
    raw = path.read_bytes()
    report["observed_sha256"] = sha256(raw).hexdigest()
    observations = json.loads(raw)
    found = {}
    if not isinstance(observations, list):
        raise ValueError("invalid_observations")
    for entry in observations:
        if (not isinstance(entry, dict) or type(entry.get("cap")) is not int
                or not isinstance(entry.get("id"), str)):
            report["execution"]["errors"].append("malformed_observation")
            continue
        key = (entry["id"], entry["cap"])
        if key not in expected:
            report["execution"]["errors"].append("unexpected_id_or_cap")
        elif key in found:
            found[key] = None
        else:
            found[key] = entry
    report["execution"]["received"] = len(observations)
    return found


def _usage(result, questions, row):
    """Parse the product disclosure without treating it as a transport log."""
    dec = result.get("decision_api") or {}
    calls, refusals = dec.get("calls", 0), dec.get("refusals", 0)
    cost = dec.get("estimated_cost_usd", 0)
    reasons = dec.get("fallback_reasons") or []
    inputs, cached = dec.get("input_tokens", 0), dec.get("cached_tokens", 0)
    stages = dec.get("stages")
    answer_issues, usage_issues = dec.get("answer_issues", {}), dec.get("usage_issues", {})
    if (type(cost) not in (float, int) or not math.isfinite(cost) or cost < 0
            or not isinstance(dec.get("model", ""), str)
            or any(type(n) is not int or n < 0 for n in (calls, refusals, inputs, cached))
            or not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons)
            or not isinstance(answer_issues, dict) or not isinstance(usage_issues, dict)
            or not all(k in {_DOC, _SEC} for k in (*answer_issues, *usage_issues))
            or any(not isinstance(details, dict) or any(
                kind not in {"missing", "invalid", "duplicate", "unexpected"}
                or type(n) is not int or n <= 0 for kind, n in details.items())
                for details in answer_issues.values())
            or not all(isinstance(reason, str) for reason in usage_issues.values())):
        raise ValueError("invalid_decision_trace")
    problems = []
    details = {
        "calls": calls, "refusals": refusals, "reported_cost_usd": cost, "estimated_cost_usd": cost,
        "reported_input_tokens": inputs, "reported_cached_tokens": cached,
        "fallback_reasons": list(dict.fromkeys(reasons)), "answer_issues": dict(answer_issues),
        "usage_issues": dict(usage_issues), "model": dec.get("model"), "problems": problems,
        "transport_attempts": len(questions) if questions is not None else None,
        "estimated_cost_incomplete": None if questions is None else False,
    }
    decision = {}
    if len(result.get("pages", [])) == 1:
        decision = result["pages"][0].get("intent_alignment", {}).get("decision_alignment") or {}
    for field, allowed in _CHOICES.items():
        if field in decision and (not isinstance(decision[field], str) or decision[field] not in allowed):
            problems.append("invalid_" + field)
    if any(not _number(v, 3 if k == "score" else 1) for k, v in decision.items()
           if k == "score" or k.endswith("_confidence")):
        problems.append("invalid_projection")
    for key, name in _PROJECTED.items():
        requested = None if questions is None else any(key in sent for sent in questions)
        if "invalid_" + _FIELDS[key] in problems:
            details[name] = "invalid"
        elif decision.get(_FIELDS[key]):
            details[name] = "received"
            if requested is False:
                problems.append("unrequested_" + name)
        elif requested:
            details[name] = "missing"
            problems.append("missing_" + name)
        else:
            details[name] = "not_requested" if requested is False else "unknown"
    if dec.get("enabled") is not True:
        problems.append("missing_trace")
    if (calls > 2 or questions is not None and calls > len(questions)
            or dec.get("used", bool(calls)) is not bool(calls)
            or not calls and inputs and not reasons):
        problems.append("inconsistent_calls")
    if stages is not None and (
        not isinstance(stages, list) or len(stages) != calls
        or stages != [s for s in (_DOC, _SEC) if s in stages]
        or decision and _DOC not in stages
        or _DOC in stages and not decision and _DOC not in answer_issues and not refusals
        or result.get("sections") and _SEC not in stages and not reasons
    ):
        problems.append("inconsistent_stages")
    if decision and not calls:
        problems.append("decision_without_successful_call")
    if (usage_issues or dec.get("estimated_cost_incomplete", False) is not False
            or cached > inputs or calls and (not inputs or "estimated_cost_usd" not in dec)):
        problems.append("cost_unknown")
        details["estimated_cost_incomplete"] = True
    if cached <= inputs and abs(cost - _cost(inputs, cached)) > 0.000000501:
        problems.append("inconsistent_cost")
    if refusals:
        problems.append("refusal")
    if reasons:
        problems.append("fallback")
    if row.get("decision_expected") and not decision.get("choice"):
        problems.append("decision_not_reached")
    if not row.get("decision_expected", True) and decision:
        problems.append("decision_on_excluded_page")
    if answer_issues and not any(p.startswith("missing_") for p in problems):
        problems.append("answer_issues")
    return details


def _check_vetoes(receipt, result, problems):
    """One URL per Korean case. Veto one passage and all fallback excerpts on that URL."""
    names = set(receipt.get("vetoes", ()))
    names.update(k for k, v in receipt["values"].items() if k in _SECTION_NAMES and v == 0)
    if not names:
        return
    spans = {tuple(span) for k, span in receipt["ranges"].items() if k in names}
    sections = result.get("sections")
    if result.get("unverified_excerpts") or any(
        isinstance(s, dict) and isinstance(s.get("char_range"), (tuple, list))
        and all(type(i) is int for i in s["char_range"]) and tuple(s["char_range"]) in spans
        for s in (sections if isinstance(sections, list) else [])
    ):
        problems.append("section_answer_not_applied")


def _reconcile(details, receipts, result, *, projection_valid=True):
    """Recover known usage even if the client never returned a research result."""
    problems = details["problems"]
    tokens = cached = parsed = refused = 0
    for receipt in receipts:
        stage = receipt["stage"]
        tokens += receipt.get("input_tokens", 0)
        cached += receipt.get("cached_tokens", 0)
        parsed += receipt["parsed"]
        refused += receipt["refusals"]
        if receipt.get("invalid_questions"):
            problems.append("invalid_questions")
        problems.extend(receipt["input_issues"])
        if result.get("decision_api") and inputs.digest(details["model"]) != receipt["model_sha256"]:
            problems.append("wrong_reported_model")
        if receipt["usage_issue"]:
            details["usage_issues"][stage] = receipt["usage_issue"]
            details["estimated_cost_incomplete"] = True
            problems.append("cost_unknown")
        if not receipt["parsed"]:
            problems.append("no_parsed_response")
            continue
        outcomes = Counter(receipt["questions"].values())
        outcomes["unexpected"] += receipt["unexpected_answers"]
        issues = {k: n for k, n in outcomes.items() if n and k not in {"valid", "refusal"}}
        if issues:
            details["answer_issues"].setdefault(stage, issues)
            if stage == _SEC or not any(p.startswith("missing_") for p in problems):
                problems.append("answer_issues")
            problems.extend("invalid_" + _FIELDS[key] for key, state in receipt["questions"].items()
                            if key in _FIELDS and state == "invalid")
        if stage == _SEC:
            _check_vetoes(receipt, result, problems)
        if not result or not projection_valid:
            # The enclosing response was lost. Do not call a valid document
            # answer missing just because the product projection is unavailable.
            for key, name in _PROJECTED.items():
                if receipt["questions"].get(key) == "valid":
                    details[name] = "valid_without_projection"
                    if "missing_" + name in problems:
                        problems.remove("missing_" + name)
            continue
        if stage == _SEC:
            # Section ordering can change. Compare by the original passage
            # coordinates, including an explicit zero that should disappear.
            scores = {tuple(span): receipt["values"].get(name)
                      for name, span in receipt["ranges"].items()}
            for section in result.get("sections", []):
                probability = scores.get(tuple(section.get("char_range", ())))
                value = section.get("intent_alignment", {}).get("decision_probability")
                expected = None if probability is None else round(probability, 4) or probability
                if expected != value or value is not None and not _number(value):
                    problems.append("section_answer_not_applied")
        elif len(result.get("pages", [])) == 1:
            applied = result["pages"][0].get("intent_alignment", {}).get("decision_alignment") or {}
            # The product projects a document only when both mandatory answers
            # are usable. Keep invalid and refused replies distinct from absence.
            states = receipt["questions"]
            pair = (states.get("doc_choice_0"), states.get("doc_score_0"))
            blocked = next((s for s in ("refusal", "invalid") if s in pair), None)
            for key, field in _PROJECTED.items():
                status = blocked if field == "document" and blocked else states.get(key)
                if status in ("refusal", "invalid") or status == "valid" and blocked:
                    details[field] = {"refusal": "refused", "invalid": "invalid",
                                      "valid": "valid_without_projection"}[status]
                    if "missing_" + field in problems:
                        problems.remove("missing_" + field)
                    if _FIELDS[key] in applied:
                        problems.append("document_answer_not_applied")
            if pair != ("valid", "valid"):
                if blocked and "decision_not_reached" in problems:
                    problems.remove("decision_not_reached")
                if applied:
                    problems.append("document_answer_not_applied")
                continue
            for name, value in receipt["values"].items():
                if applied.get(_FIELDS[name]) != (round(value, 4) if name == "doc_score_0" else value):
                    problems.append("document_answer_not_applied")
                confidence = receipt["confidences"][name]
                expected = round(confidence, 4)
                if not expected and name == "doc_score_0":
                    expected = confidence
                actual = applied.get(_FIELDS[name] + "_confidence")
                if type(actual) not in (int, float) or actual != expected:
                    problems.append("document_confidence_not_applied")
    if result.get("decision_api") and (
            details["calls"] != parsed or details["reported_input_tokens"] != tokens
            or details["reported_cached_tokens"] != cached or details["refusals"] != refused
            or result["decision_api"].get("stages") != [r["stage"] for r in receipts if r["parsed"]]):
        problems.append("trace_disagrees_with_transport")
    if refused:
        problems.append("refusal")
    details.update(receipts=receipts, calls=parsed, refusals=refused, input_tokens=tokens,
                   cached_tokens=cached, estimated_cost_usd=_cost(tokens, cached),
                   problems=list(dict.fromkeys(problems)))


def _placeholder(case, cap, *, rubric_path=None):
    return {
        "id": case["id"], "cap": cap, "expected": case["expected"], "url": case["url"],
        "case_sha256": g.fingerprint(case), "raw_sha256": g.digest(case["html"]),
        "expected_stance": case.get("expected_stance"), "execution": "not_started",
        "audit": {"target": g.target(case, rubric_path=rubric_path), "problems": []},
    }


def _score(case, result, cap, scorer, row, *, rubric_path=None):
    try:
        scored = scorer(case, result, cap)
        if (scored["id"], scored["cap"]) != (case["id"], cap):
            row["execution"] = "wrong_id_or_cap"
            return
        row.update(scored)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        # The old scorer cannot score every malformed or byte-trimmed response.
        # Still inspect what the caller saw, including the post-trim handoff.
        body = extract_html_page(case["html"].encode(), case["url"], content_type=MIME)["markdown"]
        row["audit"] = audit.inspect(case, result, body, cap, rubric_path=rubric_path)
        row["execution"] = "invalid"
        row["audit"]["problems"].append("legacy_rejected")
    problems = set((row.get("audit") or {}).get("problems", ()))
    corrupt = bool(problems & {
        "invalid_page", "invalid_alignment", "wrong_query_or_conditions",
        "source_or_storage", "malformed_response", "malformed_handoff",
    })
    trimmed_partial = (
        result.get("status") == "partial"
        and "response_byte_limit" in (result.get("warnings") or [])
        and not corrupt
    )
    hard_invalid = row["execution"] == "invalid" and not trimmed_partial
    if result.get("status") == "partial" and not hard_invalid:
        row["execution"] = "partial"
    elif not hard_invalid and (result.get("failed_urls") or result.get("status") in {"error", "failed", "read_failed"}):
        row["execution"] = "read_failed"
    limits = (result.get("limits") or {}).get("limits_reached", [])
    if (result.get("status") in {"timeout", "timed_out"}
            or any(reason == "timeout" or reason.endswith("_timeout") for reason in limits)):
        row["execution"] = "timeout"


def _charge(report, row, result, meter):
    requests = meter.questions if meter else None
    result = result if isinstance(result, dict) else {}
    if meter:
        report["decision_transport_attempts"] += len(requests)
    try:
        usage = _usage(result, requests, row)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        usage = _usage({}, requests, row)
        usage["problems"] = ["invalid_trace"]
        usage["estimated_cost_incomplete"] = True
        result = {}
    if meter and (meter.receipts or not requests):
        if meter.revision:
            usage["revision"] = meter.revision
        expected = {stage: plan.questions() for stage, plan in meter.plans.items()}
        usage["planned_questions"] = {stage: list(names) for stage, names in expected.items()}
        usage["problems"].extend(meter.input_issues)
        for stage, plan in meter.plans.items():
            usage["problems"].extend(plan.problems)
            if plan.query_sha != meter.query_sha:
                usage["problems"].append("wrong_decision_query")
            if expected[stage] and not any(r["stage"] == stage for r in meter.receipts):
                usage["problems"].append("decision_input_not_sent")
        for key, name in _PROJECTED.items():
            if key in expected.get(_DOC, {}) and usage[name] == "not_requested":
                usage[name] = "omitted"
        source = meter.sources.get(row["url"])
        if row["execution"] == "ok" and meter.sources and (
                source is None or source.content_sha256 != row["audit"].get("content_sha256")):
            usage["problems"].append("wrong_decision_version")
        meter.sources.clear()
        # A malformed page cannot be used for projection checks. Its completed
        # HTTP traffic still counts toward the budget.
        _reconcile(usage, meter.receipts, result, projection_valid=row["execution"] == "ok")
    if usage["estimated_cost_incomplete"]:
        report["estimated_cost_incomplete"] = True
    row["api"] = usage
    if set(usage["problems"]) & {"invalid_trace", "invalid_projection", "inconsistent_calls",
                                "invalid_choice", "invalid_claim_stance", "invalid_request_direction",
                                "inconsistent_stages", "document_answer_not_applied",
                                "document_confidence_not_applied", "wrong_decision_model",
                                "wrong_response_model", "wrong_reported_model", "wrong_decision_query",
                                "wrong_decision_version", "wrong_document_preview",
                                "decision_source_unverified", "wrong_decision_questions",
                                "invalid_decision_input", "unplanned_decision_input"}:
        row["audit"].update(direction_ok=None, stance_ok=None)
    report["decision_model"] = report["decision_model"] or usage["model"]
    report["decision_calls"] += usage["calls"]
    report["decision_cost_usd"] = round(report["decision_cost_usd"] + usage["estimated_cost_usd"], 8)
    report["decision_refusals"] += usage["refusals"]
    report["decision_refused_cases"] += bool(usage["refusals"])
    report["decision_fallbacks"] += len(usage["fallback_reasons"])
    report["decision_fallback_cases"] += bool(usage["fallback_reasons"])


def _offline_decision(result):
    if any(value for key, value in (result.get("decision_api") or {}).items() if key != "model"):
        return True
    for field in ("pages", "sections", "unverified_excerpts", "candidates"):
        for item in result.get(field, []):
            alignment = item.get("intent_alignment") or {}
            if (any(k in alignment or k in item for k in (
                "decision_alignment", "previous_decision_alignment", "decision_probability",
                "decision_score", "decision_confidence", "decision_unassessed",
                "decision_section_unassessed", "decision_contradiction_unresolved",
            )) or alignment.get("reason") == "decision_claim_contradiction"):
                return True
    return False


async def _evaluate(case, cap, row, report, *, scorer, saved, service, fetcher, meter, timeout, options,
                    rubric_path=None, strict_observed_sha=False):
    result, entry = None, None
    if meter:
        meter.begin_case(case)
    if saved is not None:
        key = (case["id"], cap)
        if key not in saved:
            row["execution"] = "missing"
            return
        entry = saved[key]
        if entry is None:
            row["execution"] = "duplicate"
            return
        previous = entry.get("legacy") or {}
        sha_missing = "case_sha256" not in entry or not entry.get("case_sha256")
        if (not isinstance(previous, dict)
                or (previous.get("id", case["id"]), previous.get("cap", cap)) != key
                or entry.get("url") != case["url"]
                or (strict_observed_sha and sha_missing)
                or entry.get("case_sha256", row["case_sha256"]) != row["case_sha256"]):
            row["execution"] = "wrong_input"
            return
    try:
        if entry is not None:
            result = entry.get("result")
        else:
            fetcher.case = case
            fetcher.calls.clear()
            report["execution"]["attempted"] += 1
            async with asyncio.timeout(timeout):
                result = await service.research_web(
                    case["query"], urls=[case["url"]], save_to_archive=False,
                    exclude_terms=case.get("exclude_terms"), max_chars_per_section=cap, **options)
        if not isinstance(result, dict) or not result:
            row["execution"] = "empty_response"
            return
        if entry:
            row["response_sha256"] = g.fingerprint(result)
        _score(case, result, cap, scorer, row, rubric_path=rubric_path)
        if entry and isinstance(entry.get("legacy"), dict) and entry["legacy"]:
            row["legacy_equal"] = all(row.get(k) == v for k, v in entry["legacy"].items())
        if saved is None and fetcher.calls != [case["url"]]:
            row["execution"] = "fetch_mismatch"
        if report["decisions_api"] == "off" and _offline_decision(result):
            row["execution"] = "unexpected_api_usage"
            row["audit"]["problems"].append("offline_decision")
            row["audit"].update(supported_match=False, delivery_ok=False, source_passages=0)
    except (asyncio.CancelledError, KeyboardInterrupt):
        row["execution"] = "cancelled"
        raise
    except TimeoutError:
        row["execution"] = "timeout"
    except Exception as exc:
        row.update(execution="exception", error_type=type(exc).__name__)
    finally:
        if report["decisions_api"] == "on":
            _charge(report, row, result, meter)


def _entry(name, cap, batch, quotes, summarize):
    summary = summarize(batch)
    failures = [r["id"] for r in batch if r["execution"] != "ok"
                or not r.get("ok", r.get("matched", r.get("withheld")))]
    entry = dict(suite=name, cap=cap, summary=summary, rows=batch,
                 audit=audit.summarize(batch), failures=failures)
    if quotes == "v2":
        valid = [r for r in batch if r["execution"] == "ok"]
        summary.update(weak_sections=sum(r["counts"]["weak_sections"] for r in valid),
                       source_passages=sum(r["counts"]["source_passages"] for r in valid),
                       next_actions=dict(Counter(r["next_action"] for r in valid)))
    if any("api" in row for row in batch):
        clean = [r for r in batch if r["execution"] == "ok" and r.get("api", {}).get("receipts")
                 and not r["api"]["problems"]]
        entry["without_api_issues"] = {"cases": len(clean), "summary": summarize(clean) if clean else None}
    print(name, cap, summary, "misses", failures, "audit", entry["audit"])
    return entry


def _stage_totals(usage):
    stages = {}
    for receipt in (r for u in usage for r in u.get("receipts", [])):
        totals = stages.setdefault(receipt["stage"], Counter())
        totals["attempts"] += 1
        totals["input_errors"] += bool(receipt["input_issues"] or receipt.get("invalid_questions"))
        totals["parsed"] += receipt["parsed"]
        totals["fully_answered"] += int(receipt["parsed"] and not receipt.get("invalid_questions")
                                        and not receipt["unexpected_answers"]
                                        and set(receipt["questions"].values()) == {"valid"})
        totals["input_tokens"] += receipt.get("input_tokens", 0)
        totals["cached_tokens"] += receipt.get("cached_tokens", 0)
        totals["usage_incomplete"] += bool(receipt["usage_issue"])
        totals["refusals"] += receipt["refusals"]
        totals["requested_answers"] += len(receipt["questions"])
        totals["valid_answers"] += sum(v == "valid" for v in receipt["questions"].values())
        totals["unexpected_answers"] += receipt["unexpected_answers"]
        for status in ("missing", "invalid", "duplicate", "unanswered"):
            totals[status + "_answers"] += sum(v == status for v in receipt["questions"].values())
    for totals in stages.values():
        totals["estimated_cost_usd"] = _cost(totals["input_tokens"], totals["cached_tokens"])
    return stages


def _finish(report, rows):
    state = report["execution"]
    report["audit"] = audit.summarize(rows)
    state["valid"] = report["audit"]["valid"]
    state["outcomes"] = report["audit"]["execution"]
    if report["decisions_api"] == "on":
        usage = [r.get("api", {}) for r in rows]
        report["decision_stages"] = _stage_totals(usage) if "observed_sha256" not in report else None
        state["api_observation"] = "saved_trace_only" if "observed_sha256" in report else "transport"
        state["api_errors"] = dict(Counter(p for u in usage for p in u.get("problems", [])))
        state["api_affected_cases"] = sum(bool(u.get("problems")) for u in usage)
        state["fallback_reasons"] = dict(Counter(p for u in usage for p in u.get("fallback_reasons", [])))
        for field in ("document", "direction", "stance"):
            state[field + "_requests"] = dict(Counter(u.get(field, "unobserved") for u in usage))
        if not report["decision_calls"]:
            state["errors"].append("no_successful_decision_calls")
        limit = report["max_cost_usd"]
        if "observed_sha256" not in report and limit is not None and report["decision_cost_usd"] > limit:
            state["errors"].append("cost_limit_exceeded")
    if "observed_sha256" in report:
        state["legacy_checked"] = sum("legacy_equal" in r for r in rows)
        state["legacy_mismatches"] = sum(r.get("legacy_equal") is False for r in rows)
        # Two equal snapshots can be legitimate. They do not prove two calls.
        seen = Counter((r["id"], r["response_sha256"]) for r in rows if "response_sha256" in r)
        state["identical_across_caps"] = [key for (key, _), n in seen.items() if n > 1]
    state["complete"] = state["valid"] == state["expected"] and not state["errors"] and not state.get("api_errors")
    if report["decisions_api"] == "on":
        state["api_execution_verified"] = state["complete"] if "observed_sha256" not in report else None
    return report


async def run(report, groups, *, service_type, scorer, summarize, mode="off", observed=None,
              max_cost_usd=None, timeout_seconds=90.0, quotes=None, rubric=None,
              strict_observed_sha=False):
    expected = sum(len(cases) for cases in groups.values()) * len(CAPS)
    state = {"expected": expected, "complete": False, "errors": [], "attempted": 0}
    if (slot := _CLI_REPORT.get()) is not None:
        slot["report"] = report
    rubric_path, _ = g.resolve_rubric(rubric)
    options = {} if quotes == "v1" else dict(ttl_hours=0)
    settings = {} if quotes == "v1" else dict(profile="lite", keep_originals="off", browser=False, searxng_url="")
    report.update(execution=state, decisions_api=mode, audit_version=2, runs=[],
                  replay_options={"quotes": quotes, "options": options, "settings": settings},
                  strict_observed_sha=strict_observed_sha,
                  estimated_cost_incomplete=None if mode == "on" and observed else False,
                  decision_cost_usd=0.0, decision_calls=0, decision_model=None, decision_missing=0,
                  decision_refusals=0, decision_fallbacks=0, decision_fallback_cases=0,
                  decision_refused_cases=0, decision_transport_attempts=0 if mode == "on" and not observed else None)
    try:
        rubric_id, rubric_sha = g.rubric_info(rubric_path)
        report.update(rubric_id=rubric_id, rubric_sha256=rubric_sha)
        _validate(groups, rubric_path=rubric_path)
        if (not math.isfinite(timeout_seconds) or timeout_seconds <= 0
                or max_cost_usd is not None and (not math.isfinite(max_cost_usd) or max_cost_usd < 0)):
            raise ValueError("invalid_budget")
        report["max_cost_usd"] = max_cost_usd
        planned = {(case["id"], cap) for cases in groups.values() for case in cases for cap in CAPS}
        state["caps"] = list(CAPS)
        state["unique_cases"] = len({key[0] for key in planned})
        state["unique_raw_sources"] = len({g.digest(c["html"]) for group in groups.values() for c in group})
        saved = _saved(observed, report, planned) if observed else None
    except (KeyError, TypeError, ValueError, AttributeError, OSError) as exc:
        state["errors"].append(str(exc) if type(exc) is ValueError else type(exc).__name__)
        return report

    meter, service, fetcher = None, None, FixtureFetcher()
    stop = "cost_stopped" if saved is None and max_cost_usd == 0 else None
    batches = [(name, cap, cases, [_placeholder(c, cap, rubric_path=rubric_path) for c in cases])
               for cap in CAPS for name, cases in groups.items()]
    try:
        with TemporaryDirectory(prefix="ko-eval-") as folder:
            if saved is None and not stop:
                try:
                    key = os.getenv("OPENAI_API_KEY", "").strip() if mode == "on" else ""
                    if mode == "on" and not key:
                        state["errors"].append("missing_api_key")
                        raise RuntimeError
                    cfg = Settings(db_path=Path(folder) / "archive.db", document_root=Path(folder) / "inbox",
                                   decisions_api=mode, openai_api_key=key, openai_web_search="off",
                                   ddgs_search="off", **settings)
                    if mode == "on":
                        meter = QuestionMeter()
                    service = service_type(cfg, fetcher=fetcher, allow_local_files=False,
                                           **({"decision_transport": meter} if meter else {}))
                    if meter and hasattr(service, "decision_reranker"):
                        meter.attach(service.decision_reranker, cfg.decisions_model)
                except Exception as exc:
                    state["errors"].append("setup_" + type(exc).__name__)
                    stop = "setup_failed"
            try:
                for _, cap, cases, batch in batches:
                    for case, row in zip(cases, batch):
                        if stop:
                            row["execution"] = stop
                            continue
                        await _evaluate(case, cap, row, report, scorer=scorer, saved=saved,
                                        service=service, fetcher=fetcher, meter=meter,
                                        timeout=timeout_seconds, options=options,
                                        rubric_path=rubric_path, strict_observed_sha=strict_observed_sha)
                        if saved is None and max_cost_usd is not None:
                            if report["estimated_cost_incomplete"]:
                                stop = "cost_unknown"
                            elif report["decision_cost_usd"] >= max_cost_usd:
                                stop = "cost_stopped"
            finally:
                if service:
                    try:
                        await service.aclose()
                    except Exception as exc:
                        state["errors"].append("close_" + type(exc).__name__)
                elif meter:
                    await meter.aclose()
    except (asyncio.CancelledError, KeyboardInterrupt):
        state["errors"].append("cancelled")
        raise
    finally:
        # Finalize the full plan, including an interrupted batch. Propagate the
        # cancellation after the caller's report object has been populated.
        for name, cap, _, batch in batches:
            entry = _entry(name, cap, batch, quotes, summarize)
            report["decision_missing"] += entry["summary"].get("decision_missing", 0)
            report["runs"].append(entry)
        _finish(report, [row for _, _, _, batch in batches for row in batch])
    return report


def _publish(report, output):
    """Publish a complete JSON file atomically without overwriting another run."""
    if output is None:
        if not report["execution"]["complete"]:
            print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        return
    handle = NamedTemporaryFile(dir=output.parent, mode="w", encoding="utf-8", delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            json.dump(report, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write("\n")
        if sys.platform == "win32":
            temp.rename(output)  # Windows rename fails if the target exists.
        else:
            output.hardlink_to(temp)
    finally:
        temp.unlink(missing_ok=True)


def cli(coro, output, *, offline):
    """Write unfinished runs before propagating cancellation or a nonzero exit."""
    attempts = []
    active = offline

    def guard(event, data):
        if active and event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
            attempts.append(event)
            raise RuntimeError("offline network attempt")

    if output and output.exists():
        coro.close()
        raise SystemExit("Refusing to overwrite an existing report")
    # Runner can translate task cancellation into KeyboardInterrupt. A slot
    # local to this invocation preserves the report in both cases.
    slot = {}
    token = _CLI_REPORT.set(slot)
    report = {"execution": {"complete": False, "errors": []}}
    try:
        with asyncio.Runner() as runner:
            if offline:
                runner.get_loop()  # Windows creates its socket pair here.
                sys.addaudithook(guard)
            report = runner.run(coro)
    except (asyncio.CancelledError, KeyboardInterrupt, Exception, SystemExit) as exc:
        report = slot.get("report", report)
        report["execution"]["complete"] = False
        if "cancelled" not in report["execution"]["errors"]:
            report["execution"]["errors"].append(type(exc).__name__)
        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
            raise
    finally:
        active = False
        _CLI_REPORT.reset(token)
        if offline:
            report["execution"]["network_attempts"] = attempts
        if attempts:
            report["execution"]["complete"] = False
        _publish(report, output)
    if not report["execution"]["complete"]:
        raise SystemExit(f"Incomplete replay: {report['execution']}")
