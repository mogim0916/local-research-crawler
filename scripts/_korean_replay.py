"""Shared fixture replay, accounting and fail-closed CLI for both Korean scorers."""
from __future__ import annotations

import asyncio
from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult

if __package__:
    from . import _korean_audit as audit
    from . import _korean_grounding as g
else:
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


class QuestionMeter(httpx.AsyncHTTPTransport):
    """Observe which questions actually reached the HTTP transport.

    The product trace counts successful calls and deduplicates fallback reasons.
    Neither quantity is the number of attempted HTTP requests. Store no payloads,
    request headers, credentials, or exception text.
    """
    def __init__(self):
        super().__init__(trust_env=False)
        self.questions = []

    async def handle_async_request(self, request):
        names = {q["name"] for q in json.loads(request.content)["questions"]}
        self.questions.append(names.intersection({"doc_choice_0", "req_dir", "doc_stance_0"}))
        return await super().handle_async_request(request)


def attach(row, case, result, body, cap):
    checked = audit.inspect(case, result, body, cap)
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


def _validate(groups):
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
            g.target(case)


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
    dec = result.get("decision_api") or {}
    details = {
        "calls": dec.get("calls", 0), "refusals": dec.get("refusals", 0),
        "estimated_cost_usd": dec.get("estimated_cost_usd", 0),
        "fallback_reasons": dec.get("fallback_reasons") or [],
        "model": dec.get("model"),
        "transport_attempts": len(questions) if questions is not None else None,
    }
    cost = details["estimated_cost_usd"]
    if (type(cost) not in (float, int) or not math.isfinite(cost) or cost < 0
            or any(type(details[k]) is not int or details[k] < 0 for k in ("calls", "refusals"))
            or not isinstance(details["fallback_reasons"], list)
            or not all(isinstance(reason, str) for reason in details["fallback_reasons"])):
        raise ValueError("invalid_decision_trace")
    details["fallback_reasons"] = list(dict.fromkeys(details["fallback_reasons"]))
    decision = {}
    reached = []
    if len(result.get("pages", [])) == 1:
        decision = result["pages"][0].get("intent_alignment", {}).get("decision_alignment") or {}
        reached = [k for k, field in (("doc_choice_0", "choice"), ("req_dir", "request_direction"),
                                      ("doc_stance_0", "claim_stance")) if decision.get(field)]
    problems = []
    for field, allowed in (
        ("choice", {"same_sense_relevant", "off_sense_homonym", "topical_denial_or_non_coverage",
                    "unrelated", "ambiguous_insufficient_context"}),
        ("request_direction", set(g.DIRECTIONS.values())),
        ("claim_stance", {"supports", "contradicts", "inconclusive", "not_applicable"}),
    ):
        if field in decision and decision[field] not in allowed:
            problems.append("invalid_" + field)
    for key, name in (("doc_choice_0", "document"), ("req_dir", "direction"), ("doc_stance_0", "stance")):
        requested = None if questions is None else any(key in sent for sent in questions)
        if key in reached:
            details[name] = "received"
            if requested is False:
                problems.append("unrequested_" + name)
        elif requested is True:
            details[name] = "missing"
            problems.append("missing_" + name)
        else:
            details[name] = "not_requested" if requested is False else "unknown"
    if not dec or not dec.get("enabled"):
        problems.append("missing_trace")
    if questions is not None and details["calls"] > len(questions):
        problems.append("inconsistent_calls")
    if reached and not details["calls"]:
        problems.append("decision_without_successful_call")
    if details["calls"] and ("estimated_cost_usd" not in dec or not dec.get("input_tokens")):
        problems.append("cost_unknown")
    if details["refusals"]:
        problems.append("refusal")
    if details["fallback_reasons"]:
        problems.append("fallback")
    if row.get("decision_expected") and "doc_choice_0" not in reached:
        problems.append("decision_not_reached")
    if not row.get("decision_expected", True) and reached:
        problems.append("decision_on_excluded_page")
    details["problems"] = problems
    return details


def _placeholder(case, cap):
    return {
        "id": case["id"], "cap": cap, "expected": case["expected"], "url": case["url"],
        "case_sha256": g.fingerprint(case), "raw_sha256": g.digest(case["html"]),
        "expected_stance": case.get("expected_stance"), "execution": "missing",
        "audit": {"target": g.target(case), "problems": []},
    }


def _score(case, result, cap, scorer, row):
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
        row["audit"] = audit.inspect(case, result, body, cap)
        row["execution"] = "invalid"
        row["audit"]["problems"].append("legacy_rejected")
    if result.get("status") == "partial":
        row["execution"] = "partial"
    elif result.get("failed_urls") or result.get("status") in {"error", "failed", "read_failed"}:
        row["execution"] = "read_failed"
    limits = (result.get("limits") or {}).get("limits_reached", [])
    if (result.get("status") in {"timeout", "timed_out"}
            or any(reason == "timeout" or reason.endswith("_timeout") for reason in limits)):
        row["execution"] = "timeout"


def _charge(report, row, result, meter):
    requests = meter.questions if meter else None
    if meter:
        report["decision_transport_attempts"] += len(requests)
    try:
        usage = _usage(result if isinstance(result, dict) else {}, requests, row)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        row["api"] = {"problems": ["invalid_trace"]}
        return
    row["api"] = usage
    report["decision_model"] = report["decision_model"] or usage["model"]
    report["decision_calls"] += usage["calls"]
    report["decision_cost_usd"] = round(report["decision_cost_usd"] + usage["estimated_cost_usd"], 6)
    report["decision_refusals"] += usage["refusals"]
    report["decision_refused_cases"] += bool(usage["refusals"])
    report["decision_fallbacks"] += len(usage["fallback_reasons"])
    report["decision_fallback_cases"] += bool(usage["fallback_reasons"])


async def _evaluate(case, cap, row, report, *, scorer, saved, service, fetcher, meter, timeout, options):
    result, entry = None, None
    if meter:
        meter.questions.clear()
    if saved is not None:
        key = (case["id"], cap)
        if key not in saved:
            return
        entry = saved[key]
        if entry is None:
            row["execution"] = "duplicate"
            return
        previous = entry.get("legacy") or {}
        if (not isinstance(previous, dict)
                or (previous.get("id", case["id"]), previous.get("cap", cap)) != key
                or entry.get("url") != case["url"]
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
        _score(case, result, cap, scorer, row)
        if entry and "legacy" in entry:
            row["legacy_equal"] = all(row.get(k) == v for k, v in entry["legacy"].items())
        if saved is None and fetcher.calls != [case["url"]]:
            row["execution"] = "fetch_mismatch"
        if report["decisions_api"] == "off" and (result.get("decision_api") or {}).get("calls"):
            row["execution"] = "unexpected_api_usage"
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
        clean = [r for r in batch if r["execution"] == "ok" and not r.get("api", {}).get("problems")]
        entry["without_api_issues"] = {"cases": len(clean), "summary": summarize(clean) if clean else None}
    print(name, cap, summary, "misses", failures, "audit", entry["audit"])
    return entry


def _finish(report, rows):
    state = report["execution"]
    report["audit"] = audit.summarize(rows)
    state["valid"] = report["audit"]["valid"]
    state["outcomes"] = report["audit"]["execution"]
    if report["decisions_api"] == "on":
        usage = [r.get("api", {}) for r in rows]
        state["api_errors"] = dict(Counter(p for u in usage for p in u.get("problems", [])))
        state["api_affected_cases"] = sum(bool(u.get("problems")) for u in usage)
        state["fallback_reasons"] = dict(Counter(p for u in usage for p in u.get("fallback_reasons", [])))
        for field in ("document", "direction", "stance"):
            state[field + "_requests"] = dict(Counter(u.get(field, "unobserved") for u in usage))
        if not report["decision_calls"]:
            state["errors"].append("no_successful_decision_calls")
        limit = report["max_cost_usd"]
        if limit is not None and report["decision_cost_usd"] > limit:
            state["errors"].append("cost_limit_exceeded")
    if "observed_sha256" in report:
        state["legacy_checked"] = sum("legacy_equal" in r for r in rows)
        state["legacy_mismatches"] = sum(r.get("legacy_equal") is False for r in rows)
    state["complete"] = state["valid"] == state["expected"] and not state["errors"] and not state.get("api_errors")
    return report


async def run(report, groups, *, service_type, scorer, summarize, mode="off", observed=None,
              max_cost_usd=None, timeout_seconds=90.0, quotes=None):
    expected = sum(len(cases) for cases in groups.values()) * len(CAPS)
    state = {"expected": expected, "complete": False, "errors": [], "attempted": 0}
    report.update(execution=state, decisions_api=mode, rubric_sha256=g.RUBRIC_SHA, audit_version=1, runs=[],
                  decision_cost_usd=0.0, decision_calls=0, decision_model=None, decision_missing=0,
                  decision_refusals=0, decision_fallbacks=0, decision_fallback_cases=0,
                  decision_refused_cases=0, decision_transport_attempts=0 if mode == "on" and not observed else None)
    try:
        _validate(groups)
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

    options = {} if quotes == "v1" else dict(ttl_hours=0)
    settings = {} if quotes == "v1" else dict(profile="lite", keep_originals="off", browser=False, searxng_url="")
    meter, service, fetcher = None, None, FixtureFetcher()
    stop = "cost_stopped" if saved is None and max_cost_usd == 0 else None
    rows = []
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
            except Exception as exc:
                state["errors"].append("setup_" + type(exc).__name__)
                stop = "setup_failed"
        try:
            for cap in CAPS:
                for name, cases in groups.items():
                    batch = [_placeholder(c, cap) for c in cases]
                    for case, row in zip(cases, batch):
                        if stop:
                            row["execution"] = stop
                            continue
                        await _evaluate(case, cap, row, report, scorer=scorer, saved=saved,
                                        service=service, fetcher=fetcher, meter=meter,
                                        timeout=timeout_seconds, options=options)
                        if saved is None and max_cost_usd is not None:
                            if report["decision_cost_usd"] >= max_cost_usd:
                                stop = "cost_stopped"
                            elif set(row.get("api", {}).get("problems", [])) & {
                                "invalid_trace", "missing_trace", "cost_unknown",
                            }:
                                stop = "cost_unknown"
                    entry = _entry(name, cap, batch, quotes, summarize)
                    report["decision_missing"] += entry["summary"].get("decision_missing", 0)
                    report["runs"].append(entry)
                    rows.extend(batch)
        finally:
            if service:
                try:
                    await service.aclose()
                except Exception as exc:
                    state["errors"].append("close_" + type(exc).__name__)
            elif meter:
                await meter.aclose()
    return _finish(report, rows)


def cli(coro, output, *, offline):
    """Write incomplete runs, including offline guard failures, before exiting."""
    attempts = []
    active = offline

    def guard(event, data):
        if active and event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
            attempts.append(event)
            raise RuntimeError("offline network attempt")

    if output and output.exists():
        coro.close()
        raise SystemExit("Refusing to overwrite an existing report")
    try:
        with asyncio.Runner() as runner:
            if offline:
                # Windows opens a socket pair during event-loop creation.
                runner.get_loop()
                sys.addaudithook(guard)
            report = runner.run(coro)
    except (Exception, SystemExit) as exc:
        report = {"execution": {"complete": False, "errors": [type(exc).__name__]}}
    finally:
        active = False
    if offline:
        report["execution"]["network_attempts"] = attempts
    if attempts:
        report["execution"]["complete"] = False
    failed = not report["execution"]["complete"]
    if output:
        with output.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, allow_nan=False, indent=2)
            handle.write("\n")
    elif failed:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    if failed:
        raise SystemExit(f"Incomplete replay: {report['execution']}")
