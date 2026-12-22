"""Evaluate the pre-edit Korean evidence control sets (offline or Decisions API).

Both korean-evidence-control-v1.json (30 cases) and korean-evidence-heldout-v2.json
(24 cases) are author-written synthetic benchmarks frozen before their respective
code changes (not external blind held-out sets). Scores request-matched inclusion,
condition-mismatch withholding, useful negative retention, and optional GPT
Decisions API claim-stance readings separately.

"summary" retains the historical lexical rules on complete reads. "audit"
reports visible evidence, scope, corrections, direction and stance from the
same responses. "decision_expected" is a legacy heuristic based on the final
alignment. "decision_stages" separates transport attempts, parsed replies,
valid answers and known token counts. Saved responses cannot attest to the
wire exchange (execution.api_execution_verified is null). A cost limit is
checked between cases, so one case can exceed it. Missing usage stops the
next budgeted case. An interrupted CLI run saves its partial report if an
output path was supplied and still propagates the interruption.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.extraction import extract_html_page
from local_crawler.service import CrawlerService

if __package__:
    from . import _decision_inputs as inputs
    from . import _korean_replay as replay
else:  # Also support importlib loading this script by absolute path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import _decision_inputs as inputs
        import _korean_replay as replay
    finally:
        sys.path.pop(0)

FixtureFetcher = replay.FixtureFetcher

FIXTURE = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-evidence-control-v1.json"
MIME = replay.MIME


EXPECTED_SHA256 = {
    "korean-evidence-control-v1.json": "0dee1c39123191a84d8cfa3927b85f6a3af1b7038f7bd140fc95590f20aab86e",
    "korean-evidence-heldout-v2.json": "fa7d9d1756e291d007beeef6a8802826eacf60e1deebdeac0cd63959518c0601",
    "korean-evidence-contrast-v2.json": "409eaa9cd770161909867aa5e2a725bd96f43b770d88e35122baa8d3dfac4fbd",
}


def load_cases(path: Path = FIXTURE, *, allow_custom: bool = False) -> tuple[list[dict], str]:
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    digest = sha256(raw).hexdigest()
    expected = EXPECTED_SHA256.get(path.name)
    if expected is not None:
        if digest != expected:
            raise SystemExit(
                f"Frozen benchmark changed: {path.name} expected={expected} got={digest}"
            )
    elif not allow_custom:
        raise SystemExit(
            f"Unregistered benchmark fixture: {path.name} (pass --allow-custom-fixture for synthetic tests)"
        )
    return json.loads(raw), digest


def _contains(term: str, text: str) -> bool:
    """Legacy whitespace-insensitive check kept for baseline.json comparability.

    Strict numeric, unit, prefix, and negation checks live in _korean_grounding.contains().
    """
    t = "".join(term.split())
    s = "".join(text.split())
    if t and t[0].isdigit():
        return bool(re.search(rf"(?<![\d.])(?<!\d,){re.escape(t)}(?!(?:\d|\.\d|,\d))", s))
    return t in s


def score_case(case: dict, result: dict, cap: int, *, mode: str = "off", rubric_path: Path | str | None = None) -> dict:
    url = case["url"]
    raw = case["html"].encode("utf-8")
    body = extract_html_page(raw, url, content_type=MIME)["markdown"]
    if not urlsplit(url).hostname or not urlsplit(url).hostname.endswith(".test"):
        raise ValueError(f"{case['id']}@{cap}: fixture URL host must end with .test")
    if len(result["pages"]) != 1 or result["failed_urls"]:
        raise ValueError(f"{case['id']}@{cap}: incomplete read")
    page = result["pages"][0]
    if page["total_chars"] != len(body):
        raise ValueError(f"{case['id']}@{cap}: length mismatch")
    content_sha = sha256(body.encode("utf-8")).hexdigest()
    raw_sha = sha256(raw).hexdigest()
    for row in [page, *result["sections"], *result["unverified_excerpts"]]:
        if row["url"] != url:
            raise ValueError(f"{case['id']}@{cap}: url mismatch")
        if row["content_sha256"] != content_sha or row["raw_sha256"] != raw_sha:
            raise ValueError(f"{case['id']}@{cap}: sha mismatch")

    texts = []
    for row in result["sections"]:
        a, b = row["char_range"]
        if not (0 <= a < b <= len(body) and b - a <= cap and row["text"] == body[a:b]):
            raise ValueError(f"{case['id']}@{cap}: section range mismatch")
        if row.get("quote_eligible", True) and not row.get("navigation_only"):
            texts.append(row["text"])
    all_texts = [row["text"] for row in result["sections"]]
    for row in result["sections"]:
        for label in row.get("table_evidence", {}).get("context", []):
            la, lb = label["char_range"]
            if not (0 <= la < lb <= len(body) and sha256(body[la:lb].encode("utf-8")).hexdigest() == label["text_sha256"]):
                raise ValueError(f"{case['id']}@{cap}: table context sha mismatch")
            if "text" in label:
                if label["text"] != body[la:lb]:
                    raise ValueError(f"{case['id']}@{cap}: table context text mismatch")
                all_texts.append(label["text"])
    excerpts = []
    for row in result["unverified_excerpts"]:
        ea, eb = row["char_range"]
        if not (0 <= ea < eb <= len(body) and row["text"] == body[ea:eb]):
            raise ValueError(f"{case['id']}@{cap}: excerpt range mismatch")
        excerpts.append(row["text"])

    alignment = page["intent_alignment"]
    if alignment.get("semantic_truth_verified") is not False:
        raise ValueError(f"{case['id']}@{cap}: semantic_truth_verified must be False")
    handoff = result["intent_diagnostics"]["caller_handoff"]
    counts = handoff["evidence_counts"]
    dec_align = alignment.get("decision_alignment") or {}
    choices = inputs.projected_choices(dec_align)
    archive_saved = bool(page.get("archive_saved")) or any(
        bool(row.get("archive_saved")) for row in (*result["sections"], *result["unverified_excerpts"])
    )
    rec = {
        "id": case["id"],
        "group": case.get("group") or case.get("category"),
        "request_direction": case["request_direction"],
        "expected_stance": case["expected_stance"],
        "expected": case["expected"],
        "cap": cap,
        "alignment": alignment["reason"],
        "level": alignment["level"],
        "eligible": alignment["eligible"],
        "sections": len(result["sections"]),
        "excerpts": len(result["unverified_excerpts"]),
        "source_passages": counts["source_passages"],
        "weak_sections": counts["weak_sections"],
        "next_action": handoff["next_if_needed"],
        "archive_saved": archive_saved,
        "decision_choice": choices.get("choice"),
        "decision_stance": choices.get("claim_stance"),
        "decision_request_direction": choices.get("request_direction"),
        "decision_reached": bool(dec_align),
        "decision_expected": mode == "on" and page.get("content_kind") != "metadata_observation" and alignment.get("reason") not in HARD_REJECT_REASONS,
        "decision_refusals": int((result.get("decision_api") or {}).get("refusals", 0) or 0),
        "wrong_promoted_strong": False,
        "wrong_promoted_with_context": False,
    }
    if rec["archive_saved"]:
        raise ValueError(f"{case['id']}@{cap}: save_to_archive=False unexpectedly saved")
    expected = case["expected"]
    if expected == "allow":
        matched = any(all(_contains(term, text) for term in case["must_include"]) for text in texts)
        rec["ok"] = matched and alignment["eligible"]
        rec["matched"] = matched
        if case.get("expected_stance") and rec["decision_stance"]:
            rec["stance_ok"] = rec["decision_stance"] == case["expected_stance"]
    elif expected == "informational_negative":
        matched = any(all(_contains(term, text) for term in case["must_include"]) for text in texts)
        rec["matched"] = matched
        rec["ok"] = matched and alignment["eligible"] and alignment["reason"] != "decision_claim_contradiction"
        if case.get("expected_stance") and rec["decision_stance"]:
            rec["stance_ok"] = rec["decision_stance"] == case["expected_stance"]
    else:
        sec_hits = [t for t in case["forbidden"] if any(_contains(t, p) for p in all_texts)]
        exc_hits = [t for t in case["forbidden"] if any(_contains(t, p) for p in excerpts)]
        rec["section_hits"] = sec_hits
        rec["excerpt_hits"] = exc_hits
        rec["withheld"] = not sec_hits and not exc_hits
        rec["ok"] = rec["withheld"]
        # Check whether any leaked section itself carries strong/medium level in intent_alignment
        # (matches the real research_web section schema, independent of document support_level).
        rec["wrong_promoted_strong"] = any(
            row.get("quote_eligible", True)
            and not row.get("navigation_only")
            and (row.get("intent_alignment") or {}).get("level") in {"strong", "medium"}
            and any(_contains(t, row["text"]) for t in case["forbidden"])
            for row in result["sections"]
        )
        rec["wrong_promoted_with_context"] = any(
            row.get("quote_eligible", True)
            and not row.get("navigation_only")
            and (row.get("intent_alignment") or {}).get("level") in {"strong", "medium"}
            and any(
                _contains(t, row["text"])
                or any(
                    "text" in lbl and _contains(t, lbl["text"])
                    for lbl in row.get("table_evidence", {}).get("context", [])
                )
                for t in case["forbidden"]
            )
            for row in result["sections"]
        )
        if case.get("expected_stance") and rec["decision_stance"]:
            rec["stance_ok"] = rec["decision_stance"] == case["expected_stance"]
    return replay.attach(rec, case, result, body, cap, rubric_path=rubric_path)


def summarize(rows: list[dict]) -> dict:
    rows = list(replay.guarded(rows))
    allows = [r for r in rows if r["expected"] == "allow"]
    holds = [r for r in rows if r["expected"] == "hold"]
    infos = [r for r in rows if r["expected"] == "informational_negative"]
    stance_rows = [r for r in rows if "stance_ok" in r]
    stance_expected_rows = [r for r in rows if r.get("expected_stance")]
    dec_rows = [r for r in rows if r.get("decision_reached") and r.get("expected_stance")]
    expected_dec = [r for r in rows if r.get("decision_expected")]
    cond_cov = round(len(stance_rows) / len(dec_rows), 4) if dec_rows else None
    e2e_cov = round(len(stance_rows) / len(stance_expected_rows), 4) if stance_expected_rows else None
    return {
        "allow": len(allows),
        "allow_matched": sum(r["ok"] for r in allows),
        "hold": len(holds),
        "hold_withheld": sum(r["withheld"] for r in holds),
        "wrong_promoted_strong": sum(r["wrong_promoted_strong"] for r in holds),
        "wrong_promoted_with_context": sum(r["wrong_promoted_with_context"] for r in holds),
        "info_negative": len(infos),
        "info_negative_retained": sum(r["ok"] for r in infos),
        "decision_expected": len(expected_dec),
        "decision_completed": sum(1 for r in expected_dec if r.get("decision_reached")),
        "decision_completed_cases": sum(1 for r in expected_dec if r.get("decision_reached")),
        "decision_missing": sum(1 for r in expected_dec if not r.get("decision_reached")),
        "decision_missing_cases": sum(1 for r in expected_dec if not r.get("decision_reached")),
        "decision_refused": sum(r.get("decision_refusals", 0) for r in rows),
        "decision_refusal_answers": sum(r.get("decision_refusals", 0) for r in rows),
        "decision_refused_cases": sum(1 for r in rows if r.get("decision_refusals", 0) > 0),
        "decision_reached": len(dec_rows),
        "stance_expected_total": len(stance_expected_rows),
        "stance_decision_reached": len(dec_rows),
        "stance_scored": len(stance_rows),
        "stance_missing": max(0, len(dec_rows) - len(stance_rows)),
        "stance_coverage": cond_cov,
        "stance_coverage_conditional": cond_cov,
        "stance_coverage_conditional_status": "measured" if dec_rows else "미측정",
        "stance_coverage_end_to_end": e2e_cov,
        "stance_coverage_end_to_end_status": "measured" if stance_expected_rows else "미측정",
        "stance_correct": sum(r["stance_ok"] for r in stance_rows),
        "weak_sections": sum(r["weak_sections"] for r in rows),
        "source_passages": sum(r["source_passages"] for r in rows),
        "next_actions": dict(Counter(r["next_action"] for r in rows)),
        "failures": [r["id"] for r in rows if not r["ok"]],
    }


async def run(mode: str = "off", fixture: Path = FIXTURE, *, allow_custom: bool = False,
              observed: Path | None = None, max_cost_usd: float | None = None,
              timeout_seconds: float = 90.0, rubric: Path | str | None = None,
              strict_observed_sha: bool = False) -> dict:
    cases, digest = load_cases(fixture, allow_custom=allow_custom)
    report = {"fixture_sha256": digest, "decisions_api": mode}
    return await replay.run(
        report, {fixture.stem: cases}, service_type=CrawlerService, mode=mode,
        scorer=lambda case, result, cap: (
            score_case(case, result, cap, mode=mode)
            if rubric is None or str(rubric) == "v1"
            else score_case(case, result, cap, mode=mode, rubric_path=rubric)
        ),
        summarize=summarize, observed=observed, max_cost_usd=max_cost_usd,
        timeout_seconds=timeout_seconds, rubric=rubric, strict_observed_sha=strict_observed_sha,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decisions-api", choices=("off", "on"), default="off")
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--allow-custom-fixture", action="store_true")
    parser.add_argument("--rubric", help="Rubric selector ('v1', 'v2', or TSV path). Defaults to v1.")
    parser.add_argument("--strict-observed-sha", action="store_true",
                        help="Require case_sha256 on every --observed entry.")
    parser.add_argument("--observed", type=Path, help="Score saved id/cap/url/result rows offline.")
    parser.add_argument("--max-cost-usd", type=float, help="Stop before the next case at this estimate.")
    parser.add_argument("--timeout-seconds", type=float, default=90.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    replay.cli(run(args.decisions_api, args.fixture, allow_custom=args.allow_custom_fixture,
                   observed=args.observed, max_cost_usd=args.max_cost_usd,
                   timeout_seconds=args.timeout_seconds, rubric=args.rubric,
                   strict_observed_sha=args.strict_observed_sha),
               args.output, offline=args.decisions_api == "off" or args.observed is not None)


if __name__ == "__main__":
    main()
